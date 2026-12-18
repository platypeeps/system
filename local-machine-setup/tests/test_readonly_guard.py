"""readonly_guard.py keeps agent commands against read-only targets to reads (sd:14690).

The targets come from `<config>/machine-setup/readonly-targets.json`; every
name here is synthetic.
"""

import json
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

HERE = pathlib.Path(__file__).resolve().parent.parent
GUARD = HERE / "readonly_guard.py"
sys.path.insert(0, str(HERE))

RO = "ro-cluster.example.test"
OTHER = "dev-cluster.example.test"
PORT = 10199


class Base(unittest.TestCase):
    targets = {"kube_contexts": [RO, "*-prod.example.test"],
               "hosts": ["*.ro.example.test"], "ports": [PORT]}
    current = RO

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.config = self.base / "config"
        (self.config / "machine-setup").mkdir(parents=True)
        if self.targets is not None:
            self.write_targets(self.targets)
        self.kubeconfig = self.base / "kubeconfig"
        self.kubeconfig.write_text(f"apiVersion: v1\ncurrent-context: {self.current}\n")

    def write_targets(self, data):
        text = data if isinstance(data, str) else json.dumps(data)
        (self.config / "machine-setup" / "readonly-targets.json").write_text(text)

    def run_guard(self, payload, env=None):
        base = {k: v for k, v in os.environ.items() if k not in ("KUBECONFIG", "HELM_KUBECONTEXT")}
        base.update(SYSTEM_TOOLS_CONFIG=str(self.config), HOME=str(self.base),
                    KUBECONFIG=str(self.kubeconfig))
        base.update(env or {})
        result = subprocess.run([sys.executable, str(GUARD)], input=payload, env=base,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.reason = ""
        if not result.stdout.strip():
            return "allow"
        out = json.loads(result.stdout)["hookSpecificOutput"]
        self.reason = out["permissionDecisionReason"]
        return out["permissionDecision"]

    def bash(self, command, env=None):
        return self.run_guard(json.dumps({"tool_name": "Bash", "tool_input": {"command": command},
                                          "cwd": str(self.base)}), env)

    def table(self, rows, env=None):
        for command, want in rows:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, env), want, self.reason)


class Kubectl(Base):
    def test_a_write_verb_on_a_read_only_context_is_refused(self):
        """Check 1: kubectl --context <ro> delete pod x."""
        self.assertEqual(self.bash(f"kubectl --context {RO} delete pod x"), "deny")
        self.assertIn("delete", self.reason)
        self.table([(f"kubectl --context={RO} -n x scale deploy/x --replicas=0", "deny"),
                    (f"kubectl exec -it x --context {RO} -- sh", "deny"),
                    ("kubectl --context a-prod.example.test apply -f x.yaml", "deny"),
                    (f"kubectl --context {RO} port-forward svc/x 8080", "deny"),
                    (f"kubectl --context {RO} auth reconcile -f x", "deny"),
                    (f"kubectl --context {RO} config set-context x", "deny"),
                    (f"kubectl --context {RO} some-plugin", "deny")])

    def test_a_read_on_the_read_only_current_context_is_allowed(self):
        """Check 2: kubectl get pods with a read-only current-context."""
        self.assertEqual(self.bash("kubectl get pods"), "allow")
        self.table([("kubectl -n x describe pod y", "allow"),
                    ("kubectl logs -f deploy/x --tail 50", "allow"),
                    ("kubectl get pods -o wide -A", "allow"),
                    ("kubectl auth can-i delete pods", "allow"),
                    ("kubectl config get-contexts", "allow"),
                    ("kubectl version", "allow"),
                    ("kubectl", "allow"),
                    ("kubectl delete pod x", "deny")])

    def test_a_secret_read_on_a_read_only_target_is_refused(self):
        """Check 3: kubectl get secret -n x."""
        self.assertEqual(self.bash("kubectl get secret -n x"), "deny")
        self.assertIn("secret", self.reason)
        self.table([("kubectl get Secrets -A -o yaml", "deny"),
                    ("kubectl describe secret/x", "deny"),
                    ("kubectl get pods,secrets", "deny"),
                    ("kubectl get secrets.v1 x", "deny"),
                    ("kubectl get --raw /api/v1/namespaces/x/secrets", "deny"),
                    ("kubectl get -f x.yaml", "deny"),
                    (f"kubectl --context {OTHER} get secret x", "allow")])

    def test_a_write_on_another_context_is_allowed(self):
        """Check 4: kubectl --context <other> delete pod x."""
        self.assertEqual(self.bash(f"kubectl --context {OTHER} delete pod x"), "allow")
        self.assertEqual(self.bash(f"KUBECONFIG={self.base}/none kubectl --context {OTHER} "
                                   "apply -f x"), "allow")

    def test_a_wrapped_write_is_refused(self):
        """Check 5: rtk proxy sh -c 'kubectl --context <ro> scale ...'."""
        self.assertEqual(self.bash(f"rtk proxy sh -c 'kubectl --context {RO} scale deploy/x "
                                   "--replicas=0'"), "deny")
        self.table([(f"timeout 30 kubectl --context {RO} delete pod x", "deny"),
                    (f"env A=1 kubectl --context {RO} delete pod x", "deny"),
                    (f"rtk kubectl --context {RO} delete pod x", "deny"),
                    ("cd /tmp && kubectl delete pod x", "deny"),
                    ("echo x | xargs kubectl delete pod", "deny"),
                    ("echo $(kubectl delete pod x)", "deny"),
                    (f"bash -lc \"kubectl --context {RO} cordon n\"", "deny"),
                    ("python3 -c 'import os; os.system(\"kubectl delete pod x\")'", "deny"),
                    ("echo 'kubectl delete pod x' | sh", "deny"),
                    ("bash <<'EOF'\nkubectl delete pod x\nEOF", "deny"),
                    ("git commit -m 'kubectl delete is refused now'", "allow"),
                    ("cat <<'EOF' > notes.md\nkubectl delete pod x\nEOF", "allow")])

    def test_an_unreadable_kubeconfig_refuses_kubectl(self):
        """Check 7: the target cannot be resolved while contexts are listed."""
        self.kubeconfig.unlink()
        self.assertEqual(self.bash("kubectl get pods"), "deny")
        self.assertIn("cannot tell", self.reason)
        self.table([(f"kubectl --kubeconfig {self.base}/none get pods", "deny"),
                    ('kubectl --context "$UNSET_CTX" delete pod x', "deny"),
                    (f"kubectl --context {OTHER} get pods", "allow")])

    def test_the_kubeconfig_is_read_as_kubectl_reads_it(self):
        other = self.base / "other.yaml"
        other.write_text(f"current-context: '{OTHER}'  # a comment\n")
        quoted = self.base / "quoted.json"
        quoted.write_text(json.dumps({"current-context": RO}))
        empty = self.base / "empty.yaml"
        empty.write_text("contexts: []\n")
        self.table([(f"kubectl --kubeconfig {other} delete pod x", "allow"),
                    (f"KUBECONFIG={other} kubectl delete pod x", "allow"),
                    (f"kubectl --kubeconfig={quoted} delete pod x", "deny"),
                    (f"KUBECONFIG={empty}:{other} kubectl delete pod x", "allow"),
                    (f"KUBECONFIG={empty} kubectl delete pod x", "deny"),
                    ("kubectl --kubeconfig other.yaml delete pod x", "allow"),
                    (f"kubectl --server https://api.ro.example.test:6443 --context {OTHER} "
                     "delete pod x", "deny")])

    def test_helm_reads_only_on_a_read_only_target(self):
        self.table([("helm list -A", "allow"),
                    ("helm -n x status y", "allow"),
                    ("helm get values y", "allow"),
                    ("helm upgrade y ./chart", "deny"),
                    ("helm uninstall y", "deny"),
                    (f"helm --kube-context {OTHER} upgrade y ./chart", "allow")])
        self.assertEqual(self.bash("helm upgrade y ./chart", env={"HELM_KUBECONTEXT": OTHER}),
                         "allow")


class Http(Base):
    def test_a_write_to_a_read_only_port_is_refused_and_a_read_allowed(self):
        """Check 6: curl -X POST http://127.0.0.1:<ro port>/."""
        self.assertEqual(self.bash(f"curl -X POST http://127.0.0.1:{PORT}/"), "deny")
        self.assertEqual(self.bash(f"curl http://127.0.0.1:{PORT}/"), "allow")
        self.table([(f"curl -sI localhost:{PORT}/x", "allow"),
                    (f"curl -X HEAD http://127.0.0.1:{PORT}/", "allow"),
                    (f"curl -X GET -d a=1 http://127.0.0.1:{PORT}/", "deny"),
                    (f"curl --json '{{}}' http://127.0.0.1:{PORT}/", "deny"),
                    (f"curl -sXPOST http://127.0.0.1:{PORT}/", "deny"),
                    (f"curl -T f http://127.0.0.1:{PORT}/", "deny"),
                    (f"curl -K cfg http://127.0.0.1:{PORT}/", "deny"),
                    ("curl -X DELETE https://api.ro.example.test/x", "deny"),
                    ("curl -X DELETE https://API.RO.example.test./x", "deny"),
                    ("curl -X POST https://api.example.test/x", "allow"),
                    (f"curl -X POST http://192.0.2.1:{PORT}/", "allow"),
                    ('curl -X POST "$URL"', "deny"),
                    (f"wget --post-data=a http://127.0.0.1:{PORT}/", "deny"),
                    (f"wget -q -O - http://127.0.0.1:{PORT}/", "allow"),
                    (f"http POST 127.0.0.1:{PORT}/x a=1", "deny"),
                    (f"http 127.0.0.1:{PORT}/x a==1", "allow"),
                    ("xh DELETE https://x.ro.example.test/", "deny")])

    def test_a_database_client_to_a_read_only_target_is_refused(self):
        self.table([(f"psql -h 127.0.0.1 -p {PORT} -c 'select 1'", "deny"),
                    ("psql postgres://u@db.ro.example.test/x", "deny"),
                    (f"mysql -h localhost -P {PORT}", "deny"),
                    (f"mongosh mongodb://127.0.0.1:{PORT}/x", "deny"),
                    (f"redis-cli -p {PORT} get x", "deny"),
                    ("psql -h db.example.test -p 5432", "allow"),
                    ("redis-cli get x", "allow")])
        self.assertEqual(self.bash("psql", env={"PGPORT": str(PORT)}), "deny")


class NoOverlay(Base):
    targets = None

    def test_a_machine_without_the_overlay_allows_everything(self):
        self.kubeconfig.unlink()
        self.table([(f"kubectl --context {RO} delete pod x", "allow"),
                    (f"curl -X POST http://127.0.0.1:{PORT}/", "allow")])


class HostsOnly(Base):
    targets = {"hosts": ["*.ro.example.test"]}

    def test_kubectl_is_not_fail_closed_when_no_context_is_listed(self):
        self.kubeconfig.unlink()
        self.assertEqual(self.bash("kubectl delete pod x"), "allow")


class Overlay(Base):
    def test_a_broken_overlay_refuses_guarded_commands_only(self):
        self.write_targets("{not json")
        self.assertEqual(self.bash("kubectl get pods"), "deny")
        self.assertIn("readonly-targets.json", self.reason)
        self.assertEqual(self.bash("ls -la"), "allow")

    def test_the_overlay_is_validated_over_extreme_values(self):
        import readonly_guard
        bad = [[], "x", None, {"ports": [0]}, {"ports": [65536]}, {"ports": [10 ** 30]},
               {"ports": [True]}, {"ports": [1.5]}, {"ports": [float("inf")]},
               {"ports": [5e-324]}, {"ports": ["80"]}, {"ports": [[80]]},
               {"hosts": [""]}, {"hosts": [["x"]]}, {"hosts": "x"},
               {"kube_contexts": [{"a": 1}]}, {"kube_contexts": ["a\nb"]},
               {"unknown_key": []}]
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    readonly_guard.validate(data)
        self.assertEqual(readonly_guard.validate({"ports": [1, 65535], "hosts": ["Ä.example.test"]}),
                         {"kube_contexts": [], "hosts": ["ä.example.test"], "ports": [1, 65535]})
        for text in ("1e309", "[" * 5000 + "]" * 5000):
            self.write_targets(text)
            self.assertEqual(self.bash("kubectl get pods"), "deny")

    def test_a_walker_crash_refuses(self):
        import readonly_guard
        targets = readonly_guard.validate(self.targets)
        with unittest.mock.patch.object(readonly_guard.Walk, "kubectl", side_effect=TypeError):
            shell = readonly_guard.walk("kubectl get pods", str(self.base), targets)
        self.assertIn("TypeError", shell.refused)

    def test_other_tools_and_odd_payloads_are_allowed(self):
        self.assertEqual(self.run_guard(json.dumps({"tool_name": "Read",
                                                    "tool_input": {"file_path": "x"}})), "allow")
        for raw in ("", "not json", "[]", '{"tool_name": "Bash", "tool_input": []}',
                    '{"tool_name": "Bash", "tool_input": {"command": null}}'):
            with self.subTest(raw=raw):
                self.assertEqual(self.run_guard(raw), "allow")

    def test_odd_shell_input_never_crashes_and_a_write_stays_refused(self):
        """Property: quotes, continuations, empty and very long input."""
        rng = random.Random(14690)
        alphabet = list("ab $'\"\\\n;&|()<>`#=-") + ["kubectl ", "delete ", "get ", "<<E\n",
                                                      "$(", "sh -c ", "curl ", "-X POST "]
        for _ in range(60):
            command = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
            with self.subTest(command=command):
                self.assertIn(self.bash(command), ("allow", "deny"))
        self.table([("", "allow"),
                    ("kubectl \\\n  delete pod x", "deny"),
                    ("kubectl 'delete' pod x", "deny"),
                    ("kubectl \"get\" pods", "allow"),
                    ("kubectl delete 'pod x", "deny"),
                    ("kubectl get pods " + "x " * 20000, "allow"),
                    ("kubectl " + "get " * 20000, "allow"),
                    ("kubectl delete pod " + "ü" * 5000, "deny"),
                    ("echo $(" * 400 + "kubectl delete pod x" + ")" * 400, "deny"),
                    ("echo $(" * 1000 + "kubectl get pods" + ")" * 1000, "deny")])


if __name__ == "__main__":
    unittest.main()
