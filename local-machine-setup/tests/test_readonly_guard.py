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
        # The guard reads these; the host's own values must not decide a case.
        base = {k: v for k, v in os.environ.items()
                if not k.startswith(("PG", "MYSQL", "KUBECONFIG", "HELM_"))
                and not k.lower().endswith("_proxy")}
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
                    (f"curl -X POST http://192.0.2.1:{PORT}/", "deny"),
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


class StaleKubeconfig(Base):
    """Review class 1: a part of the command changes the kubeconfig the guard read."""
    current = OTHER

    def test_a_context_change_before_a_run_is_refused(self):
        kc = self.kubeconfig
        self.table([(f"kubectl config use-context {RO} && kubectl delete pod x", "deny"),
                    (f"kubectl config use-context {RO}; helm uninstall y", "deny"),
                    (f"kubectl config use-context {RO} && sh -c 'kubectl delete pod x'", "deny"),
                    (f"kubectl config set-context {OTHER} --cluster c && kubectl get pods", "deny"),
                    (f"kubectl config rename-context {RO} x", "deny"),
                    (f"kubectx {RO} && kubectl delete pod x", "deny"),
                    ("aws eks update-kubeconfig --name c && kubectl delete pod x", "deny"),
                    ("gcloud container clusters get-credentials c && kubectl get pods", "deny"),
                    ("az aks get-credentials -n c && helm list", "deny"),
                    ("minikube start && kubectl delete pod x", "deny"),
                    (f"cp ro.yaml {kc} && kubectl delete pod x", "deny"),
                    (f"cat ro.yaml > {kc}; kubectl delete pod x", "deny"),
                    (f"kubectl config use-context {RO}", "allow"),
                    ("kubectl delete pod x", "allow"),
                    ("aws s3 ls && kubectl delete pod x", "allow"),
                    ("kubectl config view > out.txt && kubectl delete pod x", "allow")])

    def test_a_kubeconfig_set_in_the_command_is_read(self):
        ro = self.base / "ro.yaml"
        ro.write_text(f"current-context: {RO}\n")
        self.table([(f"export KUBECONFIG={ro}; kubectl delete pod x", "deny"),
                    (f"cd {self.base} && kubectl --kubeconfig ro.yaml delete pod x", "deny"),
                    (f"HELM_KUBECONTEXT={RO} helm uninstall y", "deny")])


class Credentials(Base):
    """Review class 2: an allowed read that prints credentials."""

    def test_raw_kubeconfig_and_rendered_secrets_are_refused(self):
        self.table([("kubectl config view --raw", "deny"),
                    ("kubectl config view --minify --raw -o yaml", "deny"),
                    ("kubectl config view --flatten", "deny"),
                    (f"kubectl --context {OTHER} config view --raw=true", "deny"),
                    ("helm get manifest y", "deny"),
                    ("helm get all y", "deny"),
                    ("helm get hooks y", "deny"),
                    ("kubectl config view", "allow"),
                    ("helm get values y", "allow"),
                    ("helm get notes y", "allow")])


class DatabaseTargets(Base):
    """Review class 3: a database target the parser did not read."""

    def test_every_connection_form_is_read(self):
        self.table([("psql \"host='db.ro.example.test' port=5432\"", "deny"),
                    (f"psql \"host = 127.0.0.1 port = '{PORT}'\"", "deny"),
                    (f"psql \"hostaddr=127.0.0.1 port={PORT}\"", "deny"),
                    ("psql 'host=db.example.test,db.ro.example.test'", "deny"),
                    (f"psql 'host=a.example.test,127.0.0.1 port=5432,{PORT}'", "deny"),
                    ("psql 'postgresql:///x?host=db.ro.example.test'", "deny"),
                    (f"psql 'postgresql://u@/x?host=127.0.0.1&port={PORT}'", "deny"),
                    ("psql 'service=prod'", "deny"),
                    ("PGSERVICE=prod psql", "deny"),
                    ("PGHOST=db.example.test,db.ro.example.test psql", "deny"),
                    (f"PGHOSTADDR=127.0.0.1 PGPORT={PORT} psql -h db.example.test", "deny"),
                    ("mysql --defaults-file=x.cnf", "deny"),
                    ("mysql --login-path=x", "deny"),
                    (f"mongosh --host rs0/a.example.test:1,127.0.0.1:{PORT}", "deny"),
                    ("psql \"host='db.example.test' port=5432\"", "allow"),
                    ("psql 'postgresql://a:1,b:2/x?host=db.example.test'", "allow"),
                    (f"psql 'postgresql://a:1,localhost:{PORT}/x'", "deny"),
                    ("mysql -h db.example.test -P 3306", "allow")])


class HttpRoutes(Base):
    """Review class 4: a write routed to a read-only target by an override."""

    def test_route_overrides_and_unread_config_are_refused(self):
        self.table([(f"curl -X POST --connect-to example.test:80:127.0.0.1:{PORT} "
                     "http://example.test/", "deny"),
                    ("curl -d a --connect-to ::api.ro.example.test: http://example.test/", "deny"),
                    (f"curl -X POST --resolve example.test:{PORT}:127.0.0.1 "
                     f"http://example.test:{PORT}/", "deny"),
                    (f"curl -X POST -x http://127.0.0.1:{PORT} http://example.test/", "deny"),
                    (f"curl -X POST --proxy=127.0.0.1:{PORT} http://example.test/", "deny"),
                    (f"curl -X POST --preproxy socks5://127.0.0.1:{PORT} http://example.test/",
                     "deny"),
                    (f"https_proxy=http://127.0.0.1:{PORT} curl -X POST https://example.test/",
                     "deny"),
                    ("curl -K cfg", "deny"),
                    ("wget -e robots=off --post-data=a http://example.test/", "deny"),
                    ("wget --config=x.rc http://example.test/", "deny"),
                    (f"http --proxy=http:http://127.0.0.1:{PORT} POST example.test a=1", "deny"),
                    ("curl -X POST --connect-to example.test:80:192.0.2.1:80 "
                     "http://example.test/", "allow"),
                    (f"curl -x http://127.0.0.1:{PORT} http://example.test/", "allow"),
                    ("curl -X POST --proxy '' http://example.test/", "allow")])


SECRET = "s3cr3t-token-value"


class TargetText(Base):
    """Review class, round 3: target text handled as a plain string."""

    def test_a_computed_piece_keeps_its_marker(self):
        """Kind 1: splitting or parsing a computed word must not make it static."""
        self.table([('psql "host=$H port=5432"', "deny"),
                    ('psql "postgresql://$H/x"', "deny"),
                    ('psql "postgresql:///x?host=$H"', "deny"),
                    ('psql "host=db.example.test port=$P"', "deny"),
                    ('PGPORT=$P psql -h 127.0.0.1', "deny"),
                    ('PGHOST=$H psql', "deny"),
                    ('mongosh "$URI"', "deny"),
                    ('mongosh --host "rs0/$H:27017"', "deny"),
                    ('redis-cli -u "$U"', "deny"),
                    ('http --proxy=http:$PROXY POST example.test a=1', "deny"),
                    (f'http $M 127.0.0.1:{PORT}/x', "deny"),
                    ('redis-cli get "$KEY"', "deny"),
                    ('mysql -h db.example.test -e "$SQL" "$DB"', "deny"),
                    ('curl -X POST -H "X: $H" -d "$B" https://api.example.test/', "allow")])

    def test_a_target_is_parsed_as_its_client_parses_it(self):
        """Kind 2: format sniffing, lists, quoting, encoding, numeric forms."""
        self.table([
            ("psql 'host=db.ro.example.test options=http://x'", "deny"),
            (f"psql 'host=127.0.0.1 port={PORT} application_name=a://b'", "deny"),
            ("psql 'postgresql://db.ro.example.test,a.example.test/x'", "deny"),
            (f"psql 'postgresql://a.example.test:5432,127.0.0.1:{PORT}/x'", "deny"),
            (f"psql 'postgresql://u:p@[::1]:{PORT}/x'", "deny"),
            ("psql 'postgresql://db%2Ero.example.test/x'", "deny"),
            ("psql 'host=db.r\\o.example.test,a.example.test'", "deny"),
            ("psql \"password='a\\' host=example.test' host=db.ro.example.test\"", "deny"),
            ("psql \"password='a b\"", "allow"),
            ("psql 'dbname=postgresql://db.ro.example.test/x'", "deny"),
            (f"psql -d 'host=127.0.0.1 port={PORT}'", "deny"),
            (f"mongosh 127.0.0.1:{PORT}/x", "deny"),
            (f"mongosh localhost:{PORT}", "deny"),
            (f"curl -X POST '127.0.0.1:{PORT}/x?next=http://example.test'", "deny"),
            (f"curl -X POST 'http://{{example.test,127.0.0.1}}:{PORT}/'", "deny"),
            (f"curl -X POST 'http://127.0.0.[1-2]:{PORT}/'", "deny"),
            (f"curl -X POST http://2130706433:{PORT}/", "deny"),
            (f"curl -X POST http://127.1:{PORT}/", "deny"),
            (f"curl -X POST http://0x7f.0.0.1:{PORT}/", "deny"),
            (f"curl -X POST 'http://[::ffff:127.0.0.1]:{PORT}/'", "deny"),
            ("curl -X POST http://api%2Ero.example.test/", "deny"),
            ("curl -X POST http://api\uff0ero.example.test/", "deny"),
            (f"curl -X POST 'http://example.test\\@127.0.0.1:{PORT}/'", "deny"),
            (f"curl -X POST -x '127.0.0.1:{PORT}/?a=b://c' http://example.test/", "deny"),
            (f"curl -X POST http://192.0.2.7:{PORT}/", "deny"),
            ("curl -X POST 'https://api.example.test/x?next=http://y.example.test'", "allow"),
            ("psql \"host='db.example.test' port=5432 options='-c search_path=a'\"", "allow"),
            ("psql 'postgresql://u:p@db.example.test:5432/x?sslmode=require'", "allow"),
            ("mongosh mydb", "allow"),
            ("mysql mydb host=db.ro.example.test", "deny")])

    def test_a_refusal_never_prints_an_expanded_value(self):
        """Kind 3: the walker expands variables; a message must not echo them."""
        env = {"TOKEN": SECRET}
        rows = ['curl -X POST -H "Authorization: Bearer $TOKEN" --connect-to "$ROUTE" '
                'http://example.test/',
                f'curl -X POST "https://user:$TOKEN@127.0.0.1:{PORT}/"',
                'curl -X POST "https://user:$TOKEN@example.test:bad/"',
                'curl -X POST -x "http://u:$TOKEN@proxy.ro.example.test" http://example.test/',
                'kubectl "$TOKEN" pod x',
                'kubectl config "$TOKEN" x',
                f'kubectl config "$TOKEN" {RO}',
                'kubectl config "$TOKEN" x && kubectl get pods',
                'helm "$TOKEN" y',
                'helm get "$TOKEN" y',
                'kubectl --kubeconfig "/nonexistent/$TOKEN" get pods',
                'kubectl --server "https://u:$TOKEN@api.ro.example.test" delete pod x',
                'psql "service=$TOKEN"',
                'psql -h "$TOKEN.ro.example.test"',
                'psql "postgresql://u:$TOKEN@db.ro.example.test/x"',
                'psql "postgresql://u:$TOKEN@[bad/x"']
        for command in rows:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, env), "deny")
                self.assertNotIn(SECRET, self.reason)
        self.assertEqual(self.bash('curl -X POST -H "Authorization: Bearer $TOKEN" -d "$BODY" '
                                   'https://api.example.test/', env), "allow")


class DatabaseWords(Base):
    """Lane rulings 1 and 3: a mongosh option's value before the URI hid the URI."""

    def test_every_mongosh_word_is_judged(self):
        uri = "mongodb://db.ro.example.test/app"
        self.table([(f"mongosh --eval 'db.stats()' {uri}", "deny"),
                    (f"mongo --eval 'db.stats()' {uri}", "deny"),
                    (f"mongosh --authenticationDatabase admin mongodb://127.0.0.1:{PORT}/app",
                     "deny"),
                    (f"mongosh -u admin -p secret {uri}", "deny"),
                    (f"mongosh --password secret {uri}", "deny"),
                    (f"mongosh --unmodeled value {uri}", "deny"),
                    (f'mongosh --eval "db.x.drop()" mongodb://127.0.0.1:{PORT}/app', "deny"),
                    (f"mongosh mongodb://db.example.test/app {uri}", "deny"),
                    ('mongosh --eval "$JS" mongodb://db.example.test/app', "deny"),
                    ("mongosh mongodb://db.example.test/app script.js", "allow"),
                    ("mongosh --eval 'db.stats()' mongodb://db.example.test/app", "allow")])


class DefaultPorts(Base):
    """A listed default port refuses every run of its client: no option is parsed."""
    targets = {"ports": [5432, 27017]}

    def test_a_listed_default_port_refuses_its_client(self):
        self.table([("psql postgresql://db.example.test:5433,localhost/x", "deny"),
                    ("mongosh mongodb://db.example.test:27018,127.0.0.1/x", "deny"),
                    ("PGPORT=5433 psql postgresql://db.example.test:5433,localhost/x", "deny"),
                    ("psql 'postgresql://localhost:5433/x?port=5432'", "deny"),
                    ("psql -h db.example.test -p 5433", "deny"),
                    ("mongosh mongodb://db.example.test/x", "deny"),
                    ("mysql -h db.example.test", "allow"),
                    ("redis-cli get x", "allow")])

class ReviewProbes(Base):
    """Lead review at 61f475f4: a shape the parser does not model read as safe."""

    def test_the_review_probes_are_refused(self):
        dev = self.base / "dev.yaml"
        dev.write_text(f"current-context: {OTHER}\n")
        self.table([(f"KUBECONFIG={dev}; kubectl delete pod x", "deny"),
                    ("echo ro | xargs -I {} kubectl --context {} get secrets", "deny"),
                    ("psql -a -h db.ro.example.test -c 'DELETE FROM jobs'", "deny"),
                    (f'args=(-X POST); curl "${{args[@]}}" http://localhost:{PORT}', "deny"),
                    ("echo a | xargs sh -c 'kubectl delete pod x'", "deny")])


class TextRules(Base):
    """Lead ruling on the review at 61f475f4: fail closed on text."""

    def test_rule_1_a_database_line_naming_a_target_is_refused(self):
        self.table([("psql -X --unmodeled v -h db.ro.example.test", "deny"),
                    (f"psql -p{PORT} -c 'select 1'", "deny"),
                    (f"mysql -P{PORT}", "deny"),
                    ("mongosh --unmodeled db.ro.example.test", "deny"),
                    ("psql -c '\\connect host=db.ro.example.test'", "deny"),
                    ("echo db.ro.example.test | xargs psql -h", "deny"),
                    ("psql 'service=x'", "deny"),
                    ("psql -h db.example.test -c 'select 1'", "allow"),
                    ("redis-cli -h db.example.test get x", "allow")])
        self.assertEqual(self.bash("psql", env={"PGHOST": "db.ro.example.test"}), "deny")

    def test_rule_2_an_http_write_sign_beside_a_target_is_refused(self):
        self.table([(f"curl --data-urlencode a=1 localhost:{PORT}", "deny"),
                    (f"curl -sd a localhost:{PORT}", "deny"),
                    (f"curl --request PATCH localhost:{PORT}", "deny"),
                    (f"wget --method=PUT http://127.0.0.1:{PORT}/", "deny"),
                    (f"curl $OPTS http://127.0.0.1:{PORT}/", "deny"),
                    (f"curl -X POST http://192.0.2.1:{PORT}/", "deny"),
                    (f"watch curl http://127.0.0.1:{PORT}/", "deny"),
                    (f"echo -X POST | xargs curl http://127.0.0.1:{PORT}/", "deny"),
                    (f"rtk proxy sh -c 'curl -s http://127.0.0.1:{PORT}/ | head'", "allow"),
                    (f"curl -s http://127.0.0.1:{PORT}/health", "allow"),
                    (f'curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:{PORT}/',
                     "allow"),
                    (f"curl -X GET http://127.0.0.1:{PORT}/", "allow"),
                    ("curl -X POST -d a http://example.test/", "allow")])

    def test_rule_3_kubectl_is_judged_on_every_candidate_target(self):
        dev = self.base / "dev.yaml"
        dev.write_text(f"current-context: {OTHER}\n")
        ro = self.base / "ro.yaml"
        ro.write_text(f"current-context: {RO}\n")
        self.table([(f"KUBECONFIG={dev}; kubectl delete pod x", "deny"),
                    (f"KUBECONFIG={ro} kubectl get pods; KUBECONFIG={dev} kubectl delete pod x",
                     "deny"),
                    (f'kubectl --context "$(echo {OTHER})" delete pod x', "deny"),
                    (f"export KUBECONFIG={dev}; kubectl delete pod x", "allow"),
                    (f"KUBECONFIG={dev} kubectl delete pod x", "allow"),
                    (f"KUBECONFIG={dev}; kubectl get pods", "allow")])
        self.assertEqual(self.bash("KUBECONFIG= kubectl get pods"), "deny")
        self.assertIn("cannot tell", self.reason)  # no default file under HOME

    def test_rule_4_runners_and_interpreters_are_read_or_refused(self):
        self.table([(f"find . -exec kubectl --context {OTHER} delete pod {{}} \\;", "allow"),
                    ("find . -exec kubectl delete pod {} \\;", "deny"),
                    ("parallel kubectl delete pod ::: a", "deny"),
                    ("watch 'kubectl delete pod x'", "deny"),
                    ("xargs -I R kubectl --context R get pods", "deny"),
                    ("xargs --replace kubectl --context replace.example.test delete pod {}",
                     "allow"),
                    ("node -e 'require(\"child_process\").execSync(\"curl example.test\")'",
                     "deny"),
                    ("perl -e 'system q(psql)'", "deny"),
                    ("source <(echo kubectl get pods)", "deny"),
                    ('opts=(get pods); kubectl "${opts[@]}"', "deny"),
                    ("watch kubectl get pods", "allow"),
                    ("sh -c 'kubectl get pods'", "allow"),
                    ("find . -name '*.yaml' -exec grep -l x {} +", "allow"),
                    ("echo a | xargs -n1 echo", "allow")])
        self.assertEqual(self.bash('sh -c "curl $U"'), "deny")

    def test_the_text_readers_hold_over_extreme_values(self):
        """Property: empty, long, non-ASCII, markup and newlines never crash."""
        import readonly_guard as guard
        targets = guard.validate(self.targets)
        rng = random.Random(4335)
        alphabet = list("ab09.:-$`'\"\\{}[]@*=(\n\x00ü。%") + ["10199", "-X", "${", "ro."]
        for _ in range(300):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60)))
            with self.subTest(text=text):
                self.assertIn(type(guard.names_target(text, targets)), (str, type(None)))
                self.assertIn(type(guard.write_sign(text)), (str, type(None)))
                self.assertIn(guard.unquoted_expansion(text), (True, False))
        self.assertIsNone(guard.names_target("9" * 100000, targets))
        self.assertIsNone(guard.names_target("110199 101990", targets))
        self.assertEqual(guard.names_target("-p010199", targets), f"local port {PORT}")
        self.assertEqual(guard.names_target("-hDB%2Ero.example.test", targets),
                         "*.ro.example.test")
        self.assertIsNone(guard.write_sign(""))
        self.assertTrue(guard.unquoted_expansion("a $"[:-1] + "$x"))
        self.assertFalse(guard.unquoted_expansion("'$x' \"\\$x\" $"))


class ContextsOnly(Base):
    targets = {"kube_contexts": [RO]}

    def test_http_and_database_clients_are_not_judged_without_hosts_or_ports(self):
        self.table([('psql -h "$H"', "allow"),
                    ('curl -X POST "$URL"', "allow"),
                    ("curl -X POST 'http://a b/'", "allow"),
                    ("mysql --defaults-file=x.cnf", "allow")])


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
