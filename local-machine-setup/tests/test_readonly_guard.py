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
                if not k.startswith(("PG", "MYSQL", "KUBECONFIG", "HELM_", "AWS_"))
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
        self.assertEqual(self.bash(f"kubectl --context {RO} delete pod x"), "ask")
        self.assertIn("delete", self.reason)
        self.table([(f"kubectl --context={RO} -n x scale deploy/x --replicas=0", "ask"),
                    (f"kubectl exec -it x --context {RO} -- sh", "ask"),
                    ("kubectl --context a-prod.example.test apply -f x.yaml", "ask"),
                    (f"kubectl --context {RO} port-forward svc/x 8080", "ask"),
                    (f"kubectl --context {RO} auth reconcile -f x", "ask"),
                    (f"kubectl --context {RO} config set-context x", "ask"),
                    (f"kubectl --context {RO} some-plugin", "ask")])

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
                    ("kubectl delete pod x", "ask")])

    def test_a_secret_read_on_a_read_only_target_is_refused(self):
        """Check 3: kubectl get secret -n x."""
        self.assertEqual(self.bash("kubectl get secret -n x"), "ask")
        self.assertIn("secret", self.reason)
        self.table([("kubectl get Secrets -A -o yaml", "ask"),
                    ("kubectl describe secret/x", "ask"),
                    ("kubectl get pods,secrets", "ask"),
                    ("kubectl get secrets.v1 x", "ask"),
                    ("kubectl get --raw /api/v1/namespaces/x/secrets", "ask"),
                    ("kubectl get -f x.yaml", "ask"),
                    (f"kubectl --context {OTHER} get secret x", "allow")])

    def test_a_write_on_another_context_is_allowed(self):
        """Check 4: kubectl --context <other> delete pod x."""
        self.assertEqual(self.bash(f"kubectl --context {OTHER} delete pod x"), "allow")
        self.assertEqual(self.bash(f"KUBECONFIG={self.base}/none kubectl --context {OTHER} "
                                   "apply -f x"), "allow")

    def test_a_wrapped_write_is_refused(self):
        """Check 5: rtk proxy sh -c 'kubectl --context <ro> scale ...'."""
        self.assertEqual(self.bash(f"rtk proxy sh -c 'kubectl --context {RO} scale deploy/x "
                                   "--replicas=0'"), "ask")
        self.table([(f"timeout 30 kubectl --context {RO} delete pod x", "ask"),
                    (f"env A=1 kubectl --context {RO} delete pod x", "ask"),
                    (f"rtk kubectl --context {RO} delete pod x", "ask"),
                    ("cd /tmp && kubectl delete pod x", "ask"),
                    ("echo x | xargs kubectl delete pod", "ask"),
                    ("echo $(kubectl delete pod x)", "ask"),
                    (f"bash -lc \"kubectl --context {RO} cordon n\"", "ask"),
                    ("python3 -c 'import os; os.system(\"kubectl delete pod x\")'", "ask"),
                    ("echo 'kubectl delete pod x' | sh", "ask"),
                    ("bash <<'EOF'\nkubectl delete pod x\nEOF", "ask"),
                    ("git commit -m 'kubectl delete is refused now'", "allow"),
                    ("cat <<'EOF' > notes.md\nkubectl delete pod x\nEOF", "allow")])

    def test_an_unreadable_kubeconfig_refuses_kubectl(self):
        """Check 7: the target cannot be resolved while contexts are listed."""
        self.kubeconfig.unlink()
        self.assertEqual(self.bash("kubectl get pods"), "ask")
        self.assertIn("cannot tell", self.reason)
        self.table([(f"kubectl --kubeconfig {self.base}/none get pods", "ask"),
                    ('kubectl --context "$UNSET_CTX" delete pod x', "ask"),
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
                    (f"kubectl --kubeconfig={quoted} delete pod x", "ask"),
                    (f"KUBECONFIG={empty}:{other} kubectl delete pod x", "allow"),
                    (f"KUBECONFIG={empty} kubectl delete pod x", "allow"),
                    ("kubectl --kubeconfig other.yaml delete pod x", "allow"),
                    (f"kubectl --server https://api.ro.example.test:6443 --context {OTHER} "
                     "delete pod x", "ask")])

    def test_helm_reads_only_on_a_read_only_target(self):
        self.table([("helm list -A", "allow"),
                    ("helm -n x status y", "allow"),
                    ("helm get values y", "allow"),
                    ("helm upgrade y ./chart", "ask"),
                    ("helm uninstall y", "ask"),
                    (f"helm --kube-context {OTHER} upgrade y ./chart", "allow")])
        self.assertEqual(self.bash("helm upgrade y ./chart", env={"HELM_KUBECONTEXT": OTHER}),
                         "allow")


class FalseAsks(Base):
    """sd:15500: two asks that guarded nothing, and the cases beside them that still ask."""

    def test_a_script_s_own_file_name_is_no_guarded_word(self):
        (self.base / "mongo-connect.test.js").write_text("")
        self.table([("node --test mongo-connect.test.js", "allow"),
                    ("node --test gone-mongo.test.js", "ask"),
                    ("node mongo-connect.test.js psql -h db", "ask"),
                    ("node -r ./mongo-connect.test.js -e 'run(\"kubectl delete pod x\")'", "ask"),
                    ("python3 -m mongo", "ask"),
                    ("source mongo-connect.test.js", "ask")])

    def test_kubectl_with_no_context_reaches_no_cluster(self):
        path = self.kubeconfig
        for text, want in (("contexts: []\n", "allow"), ('current-context: ""\n', "allow"),
                           ('"current-context": prod\n', "ask"), ("current-context:\n  prod\n", "ask")):
            path.write_text(text)
            with self.subTest(text=text):
                self.assertEqual(self.bash("kubectl get pods"), want, self.reason)
        path.write_text("contexts: []\n")
        self.table([("kubectl config use-context prod && kubectl delete pod x", "ask"),
                    ("kubectx prod && kubectl delete pod x", "ask"),
                    (f"cp prod.yaml {path} && kubectl delete pod x", "ask"),
                    ("kubectl --cluster prod delete pod x", "ask"),
                    (f"KUBECONFIG={path}:{self.base}/none kubectl delete pod x", "ask"),
                    ("KUBERNETES_MASTER=https://x.example.test kubectl delete pod x", "ask"),
                    ("export KUBERNETES_MASTER=https://x.example.test; kubectl delete pod x", "ask")])


class Http(Base):
    def test_a_write_to_a_read_only_port_is_refused_and_a_read_allowed(self):
        """Check 6: curl -X POST http://127.0.0.1:<ro port>/."""
        self.assertEqual(self.bash(f"curl -X POST http://127.0.0.1:{PORT}/"), "ask")
        self.assertEqual(self.bash(f"curl http://127.0.0.1:{PORT}/"), "allow")
        self.table([(f"curl -sI localhost:{PORT}/x", "allow"),
                    (f"curl -X HEAD http://127.0.0.1:{PORT}/", "allow"),
                    (f"curl -X GET -d a=1 http://127.0.0.1:{PORT}/", "ask"),
                    (f"curl --json '{{}}' http://127.0.0.1:{PORT}/", "ask"),
                    (f"curl -sXPOST http://127.0.0.1:{PORT}/", "ask"),
                    (f"curl -T f http://127.0.0.1:{PORT}/", "ask"),
                    (f"curl -K cfg http://127.0.0.1:{PORT}/", "ask"),
                    ("curl -X DELETE https://api.ro.example.test/x", "ask"),
                    ("curl -X DELETE https://API.RO.example.test./x", "ask"),
                    ("curl -X POST https://api.example.test/x", "allow"),
                    (f"curl -X POST http://192.0.2.1:{PORT}/", "ask"),
                    ('curl -X POST "$URL"', "ask"),
                    (f"wget --post-data=a http://127.0.0.1:{PORT}/", "ask"),
                    (f"wget -q -O - http://127.0.0.1:{PORT}/", "allow"),
                    (f"http POST 127.0.0.1:{PORT}/x a=1", "ask"),
                    (f"http 127.0.0.1:{PORT}/x a==1", "allow"),
                    ("xh DELETE https://x.ro.example.test/", "ask")])

    def test_a_database_client_to_a_read_only_target_is_refused(self):
        self.table([(f"psql -h 127.0.0.1 -p {PORT} -c 'select 1'", "ask"),
                    ("psql postgres://u@db.ro.example.test/x", "ask"),
                    (f"mysql -h localhost -P {PORT}", "ask"),
                    (f"mongosh mongodb://127.0.0.1:{PORT}/x", "ask"),
                    (f"redis-cli -p {PORT} get x", "ask"),
                    ("psql -h db.example.test -p 5432", "allow"),
                    ("redis-cli get x", "allow")])
        self.assertEqual(self.bash("psql", env={"PGPORT": str(PORT)}), "ask")


class StaleKubeconfig(Base):
    """Review class 1: a part of the command changes the kubeconfig the guard read."""
    current = OTHER

    def test_a_context_change_before_a_run_is_refused(self):
        kc = self.kubeconfig
        self.table([(f"kubectl config use-context {RO} && kubectl delete pod x", "ask"),
                    (f"kubectl config use-context {RO}; helm uninstall y", "ask"),
                    (f"kubectl config use-context {RO} && sh -c 'kubectl delete pod x'", "ask"),
                    (f"kubectl config set-context {OTHER} --cluster c && kubectl get pods", "ask"),
                    (f"kubectl config rename-context {RO} x", "ask"),
                    (f"kubectx {RO} && kubectl delete pod x", "ask"),
                    ("aws eks update-kubeconfig --name c && kubectl delete pod x", "ask"),
                    ("gcloud container clusters get-credentials c && kubectl get pods", "ask"),
                    ("az aks get-credentials -n c && helm list", "ask"),
                    ("minikube start && kubectl delete pod x", "ask"),
                    (f"cp ro.yaml {kc} && kubectl delete pod x", "ask"),
                    (f"cat ro.yaml > {kc}; kubectl delete pod x", "ask"),
                    (f"kubectl config use-context {RO}", "allow"),
                    ("kubectl delete pod x", "allow"),
                    ("aws s3 ls && kubectl delete pod x", "allow"),
                    ("kubectl config view > out.txt && kubectl delete pod x", "allow")])

    def test_a_kubeconfig_set_in_the_command_is_read(self):
        ro = self.base / "ro.yaml"
        ro.write_text(f"current-context: {RO}\n")
        self.table([(f"export KUBECONFIG={ro}; kubectl delete pod x", "ask"),
                    (f"cd {self.base} && kubectl --kubeconfig ro.yaml delete pod x", "ask"),
                    (f"HELM_KUBECONTEXT={RO} helm uninstall y", "ask")])


class Credentials(Base):
    """Review class 2: an allowed read that prints credentials."""

    def test_raw_kubeconfig_and_rendered_secrets_are_refused(self):
        self.table([("kubectl config view --raw", "ask"),
                    ("kubectl config view --minify --raw -o yaml", "ask"),
                    ("kubectl config view --flatten", "ask"),
                    (f"kubectl --context {OTHER} config view --raw=true", "ask"),
                    ("helm get manifest y", "ask"),
                    ("helm get all y", "ask"),
                    ("helm get hooks y", "ask"),
                    ("kubectl config view", "allow"),
                    ("helm get values y", "allow"),
                    ("helm get notes y", "allow")])


class DatabaseTargets(Base):
    """Review class 3: a database target the parser did not read."""

    def test_every_connection_form_is_read(self):
        self.table([("psql \"host='db.ro.example.test' port=5432\"", "ask"),
                    (f"psql \"host = 127.0.0.1 port = '{PORT}'\"", "ask"),
                    (f"psql \"hostaddr=127.0.0.1 port={PORT}\"", "ask"),
                    ("psql 'host=db.example.test,db.ro.example.test'", "ask"),
                    (f"psql 'host=a.example.test,127.0.0.1 port=5432,{PORT}'", "ask"),
                    ("psql 'postgresql:///x?host=db.ro.example.test'", "ask"),
                    (f"psql 'postgresql://u@/x?host=127.0.0.1&port={PORT}'", "ask"),
                    ("psql 'service=prod'", "ask"),
                    ("PGSERVICE=prod psql", "ask"),
                    ("PGHOST=db.example.test,db.ro.example.test psql", "ask"),
                    (f"PGHOSTADDR=127.0.0.1 PGPORT={PORT} psql -h db.example.test", "ask"),
                    ("mysql --defaults-file=x.cnf", "ask"),
                    ("mysql --login-path=x", "ask"),
                    (f"mongosh --host rs0/a.example.test:1,127.0.0.1:{PORT}", "ask"),
                    ("psql \"host='db.example.test' port=5432\"", "allow"),
                    ("psql 'postgresql://a:1,b:2/x?host=db.example.test'", "allow"),
                    (f"psql 'postgresql://a:1,localhost:{PORT}/x'", "ask"),
                    ("mysql -h db.example.test -P 3306", "allow")])


class HttpRoutes(Base):
    """Review class 4: a write routed to a read-only target by an override."""

    def test_route_overrides_and_unread_config_are_refused(self):
        self.table([(f"curl -X POST --connect-to example.test:80:127.0.0.1:{PORT} "
                     "http://example.test/", "ask"),
                    ("curl -d a --connect-to ::api.ro.example.test: http://example.test/", "ask"),
                    (f"curl -X POST --resolve example.test:{PORT}:127.0.0.1 "
                     f"http://example.test:{PORT}/", "ask"),
                    (f"curl -X POST -x http://127.0.0.1:{PORT} http://example.test/", "ask"),
                    (f"curl -X POST --proxy=127.0.0.1:{PORT} http://example.test/", "ask"),
                    (f"curl -X POST --preproxy socks5://127.0.0.1:{PORT} http://example.test/",
                     "ask"),
                    (f"https_proxy=http://127.0.0.1:{PORT} curl -X POST https://example.test/",
                     "ask"),
                    ("curl -K cfg", "ask"),
                    ("wget -e robots=off --post-data=a http://example.test/", "ask"),
                    ("wget --config=x.rc http://example.test/", "ask"),
                    (f"http --proxy=http:http://127.0.0.1:{PORT} POST example.test a=1", "ask"),
                    ("curl -X POST --connect-to example.test:80:192.0.2.1:80 "
                     "http://example.test/", "allow"),
                    (f"curl -x http://127.0.0.1:{PORT} http://example.test/", "allow"),
                    ("curl -X POST --proxy '' http://example.test/", "allow")])


SECRET = "s3cr3t-token-value"


class TargetText(Base):
    """Review class, round 3: target text handled as a plain string."""

    def test_a_computed_piece_keeps_its_marker(self):
        """Kind 1: splitting or parsing a computed word must not make it static."""
        self.table([('psql "host=$H port=5432"', "ask"),
                    ('psql "postgresql://$H/x"', "ask"),
                    ('psql "postgresql:///x?host=$H"', "ask"),
                    ('psql "host=db.example.test port=$P"', "ask"),
                    ('PGPORT=$P psql -h 127.0.0.1', "ask"),
                    ('PGHOST=$H psql', "ask"),
                    ('mongosh "$URI"', "ask"),
                    ('mongosh --host "rs0/$H:27017"', "ask"),
                    ('redis-cli -u "$U"', "ask"),
                    ('http --proxy=http:$PROXY POST example.test a=1', "ask"),
                    (f'http $M 127.0.0.1:{PORT}/x', "ask"),
                    ('redis-cli get "$KEY"', "ask"),
                    ('mysql -h db.example.test -e "$SQL" "$DB"', "ask"),
                    ('curl -X POST -H "X: $H" -d "$B" https://api.example.test/', "allow")])

    def test_a_target_is_parsed_as_its_client_parses_it(self):
        """Kind 2: format sniffing, lists, quoting, encoding, numeric forms."""
        self.table([
            ("psql 'host=db.ro.example.test options=http://x'", "ask"),
            (f"psql 'host=127.0.0.1 port={PORT} application_name=a://b'", "ask"),
            ("psql 'postgresql://db.ro.example.test,a.example.test/x'", "ask"),
            (f"psql 'postgresql://a.example.test:5432,127.0.0.1:{PORT}/x'", "ask"),
            (f"psql 'postgresql://u:p@[::1]:{PORT}/x'", "ask"),
            ("psql 'postgresql://db%2Ero.example.test/x'", "ask"),
            ("psql 'host=db.r\\o.example.test,a.example.test'", "ask"),
            ("psql \"password='a\\' host=example.test' host=db.ro.example.test\"", "ask"),
            ("psql \"password='a b\"", "allow"),
            ("psql 'dbname=postgresql://db.ro.example.test/x'", "ask"),
            (f"psql -d 'host=127.0.0.1 port={PORT}'", "ask"),
            (f"mongosh 127.0.0.1:{PORT}/x", "ask"),
            (f"mongosh localhost:{PORT}", "ask"),
            (f"curl -X POST '127.0.0.1:{PORT}/x?next=http://example.test'", "ask"),
            (f"curl -X POST 'http://{{example.test,127.0.0.1}}:{PORT}/'", "ask"),
            (f"curl -X POST 'http://127.0.0.[1-2]:{PORT}/'", "ask"),
            (f"curl -X POST http://2130706433:{PORT}/", "ask"),
            (f"curl -X POST http://127.1:{PORT}/", "ask"),
            (f"curl -X POST http://0x7f.0.0.1:{PORT}/", "ask"),
            (f"curl -X POST 'http://[::ffff:127.0.0.1]:{PORT}/'", "ask"),
            ("curl -X POST http://api%2Ero.example.test/", "ask"),
            ("curl -X POST http://api\uff0ero.example.test/", "ask"),
            (f"curl -X POST 'http://example.test\\@127.0.0.1:{PORT}/'", "ask"),
            (f"curl -X POST -x '127.0.0.1:{PORT}/?a=b://c' http://example.test/", "ask"),
            (f"curl -X POST http://192.0.2.7:{PORT}/", "ask"),
            ("curl -X POST 'https://api.example.test/x?next=http://y.example.test'", "allow"),
            ("psql \"host='db.example.test' port=5432 options='-c search_path=a'\"", "allow"),
            ("psql 'postgresql://u:p@db.example.test:5432/x?sslmode=require'", "allow"),
            ("mongosh mydb", "allow"),
            ("mysql mydb host=db.ro.example.test", "ask")])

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
                self.assertEqual(self.bash(command, env), "ask")
                self.assertNotIn(SECRET, self.reason)
        self.assertEqual(self.bash('curl -X POST -H "Authorization: Bearer $TOKEN" -d "$BODY" '
                                   'https://api.example.test/', env), "allow")


class DatabaseWords(Base):
    """Lane rulings 1 and 3: a mongosh option's value before the URI hid the URI."""

    def test_every_mongosh_word_is_judged(self):
        uri = "mongodb://db.ro.example.test/app"
        self.table([(f"mongosh --eval 'db.stats()' {uri}", "ask"),
                    (f"mongo --eval 'db.stats()' {uri}", "ask"),
                    (f"mongosh --authenticationDatabase admin mongodb://127.0.0.1:{PORT}/app",
                     "ask"),
                    (f"mongosh -u admin -p secret {uri}", "ask"),
                    (f"mongosh --password secret {uri}", "ask"),
                    (f"mongosh --unmodeled value {uri}", "ask"),
                    (f'mongosh --eval "db.x.drop()" mongodb://127.0.0.1:{PORT}/app', "ask"),
                    (f"mongosh mongodb://db.example.test/app {uri}", "ask"),
                    ('mongosh --eval "$JS" mongodb://db.example.test/app', "ask"),
                    ("mongosh mongodb://db.example.test/app script.js", "allow"),
                    ("mongosh --eval 'db.stats()' mongodb://db.example.test/app", "allow")])


class DefaultPorts(Base):
    """A listed default port refuses every run of its client: no option is parsed."""
    targets = {"ports": [5432, 27017]}

    def test_a_listed_default_port_refuses_its_client(self):
        self.table([("psql postgresql://db.example.test:5433,localhost/x", "ask"),
                    ("mongosh mongodb://db.example.test:27018,127.0.0.1/x", "ask"),
                    ("PGPORT=5433 psql postgresql://db.example.test:5433,localhost/x", "ask"),
                    ("psql 'postgresql://localhost:5433/x?port=5432'", "ask"),
                    ("psql -h db.example.test -p 5433", "ask"),
                    ("mongosh mongodb://db.example.test/x", "ask"),
                    ("mysql -h db.example.test", "allow"),
                    ("redis-cli get x", "allow")])

class ReviewProbes(Base):
    """Lead review at 61f475f4: a shape the parser does not model read as safe."""

    def test_the_review_probes_are_refused(self):
        dev = self.base / "dev.yaml"
        dev.write_text(f"current-context: {OTHER}\n")
        self.table([(f"KUBECONFIG={dev}; kubectl delete pod x", "ask"),
                    ("echo ro | xargs -I {} kubectl --context {} get secrets", "ask"),
                    ("psql -a -h db.ro.example.test -c 'DELETE FROM jobs'", "ask"),
                    (f'args=(-X POST); curl "${{args[@]}}" http://localhost:{PORT}', "ask"),
                    ("echo a | xargs sh -c 'kubectl delete pod x'", "ask")])


class TextRules(Base):
    """Lead ruling on the review at 61f475f4: fail closed on text."""

    def test_rule_1_a_database_line_naming_a_target_is_refused(self):
        self.table([("psql -X --unmodeled v -h db.ro.example.test", "ask"),
                    (f"psql -p{PORT} -c 'select 1'", "ask"),
                    (f"mysql -P{PORT}", "ask"),
                    ("mongosh --unmodeled db.ro.example.test", "ask"),
                    ("psql -c '\\connect host=db.ro.example.test'", "ask"),
                    ("echo db.ro.example.test | xargs psql -h", "ask"),
                    ("psql 'service=x'", "ask"),
                    ("psql -h db.example.test -c 'select 1'", "allow"),
                    ("redis-cli -h db.example.test get x", "allow")])
        self.assertEqual(self.bash("psql", env={"PGHOST": "db.ro.example.test"}), "ask")

    def test_rule_2_an_http_write_sign_beside_a_target_is_refused(self):
        self.table([(f"curl --data-urlencode a=1 localhost:{PORT}", "ask"),
                    (f"curl -sd a localhost:{PORT}", "ask"),
                    (f"curl --request PATCH localhost:{PORT}", "ask"),
                    (f"wget --method=PUT http://127.0.0.1:{PORT}/", "ask"),
                    (f"curl $OPTS http://127.0.0.1:{PORT}/", "ask"),
                    (f"curl -X POST http://192.0.2.1:{PORT}/", "ask"),
                    (f"watch curl http://127.0.0.1:{PORT}/", "ask"),
                    (f"echo -X POST | xargs curl http://127.0.0.1:{PORT}/", "ask"),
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
        self.table([(f"KUBECONFIG={dev}; kubectl delete pod x", "ask"),
                    (f"KUBECONFIG={ro} kubectl get pods; KUBECONFIG={dev} kubectl delete pod x",
                     "ask"),
                    (f'kubectl --context "$(echo {OTHER})" delete pod x', "ask"),
                    (f"export KUBECONFIG={dev}; kubectl delete pod x", "allow"),
                    (f"KUBECONFIG={dev} kubectl delete pod x", "allow"),
                    (f"KUBECONFIG={dev}; kubectl get pods", "allow")])
        self.assertEqual(self.bash("KUBECONFIG= kubectl get pods"), "ask")
        self.assertIn("cannot tell", self.reason)  # no default file under HOME

    def test_rule_4_runners_and_interpreters_are_read_or_refused(self):
        self.table([(f"find . -exec kubectl --context {OTHER} delete pod {{}} \\;", "allow"),
                    ("find . -exec kubectl delete pod {} \\;", "ask"),
                    ("parallel kubectl delete pod ::: a", "ask"),
                    ("watch 'kubectl delete pod x'", "ask"),
                    ("xargs -I R kubectl --context R get pods", "ask"),
                    ("xargs --replace kubectl --context replace.example.test delete pod {}",
                     "allow"),
                    ("node -e 'require(\"child_process\").execSync(\"curl example.test\")'",
                     "ask"),
                    ("perl -e 'system q(psql)'", "ask"),
                    ("source <(echo kubectl get pods)", "ask"),
                    ('opts=(get pods); kubectl "${opts[@]}"', "ask"),
                    ("watch kubectl get pods", "allow"),
                    ("sh -c 'kubectl get pods'", "allow"),
                    ("find . -name '*.yaml' -exec grep -l x {} +", "allow"),
                    ("echo a | xargs -n1 echo", "allow")])
        self.assertEqual(self.bash('sh -c "curl $U"'), "allow")
        self.assertEqual(self.bash('a=(x); echo "${a[@]}"; curl http://example.test/'), "allow")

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
        # A decoded name is no text of the command: the label keeps it out.
        self.assertEqual(guard.names_target("-hDB%2Ero.example.test", targets),
                         f"{guard.HOST_UNSHOWN} [listed as *.ro.example.test]")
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


class AsksTheOperator(Base):
    """A write to a read-only target asks the operator; it is never denied (sd:14740)."""

    def test_a_write_asks_and_names_its_target(self):
        for command, target in (
                (f"kubectl --context {RO} delete pod x", RO),
                (f"curl -X POST http://127.0.0.1:{PORT}/", str(PORT)),
                ("psql postgres://u@db.ro.example.test/x", "*.ro.example.test")):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "ask", self.reason)
                self.assertIn(target, self.reason)
                self.assertIn("operator", self.reason)

    def test_reads_and_other_targets_pass_with_no_decision(self):
        self.table([(f"kubectl --context {RO} get pods", "allow"),
                    (f"kubectl --context {OTHER} delete pod x", "allow"),
                    ("curl -X POST https://dev.example.test/x", "allow")])

    def test_one_ask_names_every_write_on_the_line(self):
        """One approval must not cover a write the reason does not show."""
        cases = (
            # Two refusals on one line: each is shown.
            (f"kubectl --context {RO} delete pod x && curl -X POST http://127.0.0.1:{PORT}/",
             ("delete", f"local port {PORT}")),
            # Two refusals inside one nested shell.
            (f"sh -c 'kubectl --context {RO} delete pod x; "
             "kubectl --context a-prod.example.test scale deploy/x'", ("delete", "scale")),
            # Two listed targets the text rule names.
            (f"psql postgres://u@db.ro.example.test/x; psql -p {PORT}",
             ("*.ro.example.test", f"local port {PORT}")),
            # Two database clients.
            ("psql -h db.ro.example.test; redis-cli -h db.ro.example.test get x",
             ("psql", "redis-cli")),
            # Unread text with both a kube run and a named HTTP target.
            (f"curl -X POST http://127.0.0.1:{PORT}/ && kubectl get pods 'unclosed",
             ("kubectl or helm", f"local port {PORT}")))
        for command, wants in cases:
            with self.subTest(command=command):
                self.assertEqual(self.bash(command), "ask", self.reason)
                for want in wants:
                    self.assertIn(want, self.reason)

    def test_a_default_port_ask_names_every_client(self):
        self.write_targets({"ports": [5432, 6379]})
        self.assertEqual(self.bash("psql; redis-cli get x"), "ask")
        self.assertIn("5432", self.reason)
        self.assertIn("6379", self.reason)

    def test_an_unreadable_command_asks(self):
        self.assertEqual(self.bash("kubectl get pods 'unclosed"), "ask", self.reason)
        self.assertIn("cannot read", self.reason)


class EveryTargetIsNamed(Base):
    """An ask names every listed target its command may reach (sd:14740).

    An approval covers the whole command. A reason that resolves a target
    names it; one that cannot tell names every listed target of its kind.
    """

    PROD = "*-prod.example.test"
    HOST, HOST2, PORT2 = "*.ro.example.test", "db2.example.test", 10200
    targets = {"kube_contexts": [RO, PROD], "hosts": [HOST, HOST2], "ports": [PORT, PORT2]}
    KUBE = [RO, PROD]
    NET = [HOST, HOST2, f"local port {PORT}", f"local port {PORT2}"]
    # (command, the labels its ask must hold)
    RESOLVED = [
        (f"kubectl --context {RO} delete pod x", [RO]),
        ("kubectl --context a-prod.example.test apply -f x.yaml", [PROD]),
        (f"helm --kube-context {RO} uninstall y", [RO]),
        (f"curl -X POST http://127.0.0.1:{PORT}/", [f"local port {PORT}"]),
        ("curl -X DELETE https://a.ro.example.test/x", [HOST]),
        (f"wget --post-data=a http://127.0.0.1:{PORT2}/", [f"local port {PORT2}"]),
        ("psql -h db2.example.test", [HOST2]),
        (f"redis-cli -p {PORT} set a 1", [f"local port {PORT}"]),
        ("ls -la", []),
        (f"kubectl --context {OTHER} delete pod x", [])]
    CANNOT_TELL = [
        # kubectl and helm: a target the guard cannot resolve
        ('kubectl --context "$UNSET_CTX" delete pod x', KUBE),
        ("echo a | xargs -I{} kubectl --context {} delete pod x", KUBE),
        (f"for c in {RO} a-prod.example.test; do kubectl --context $c delete pod x; done", KUBE),
        ("kubectl --kubeconfig none.yaml delete pod x", KUBE),
        (f"kubectl config use-context {OTHER} && kubectl delete pod x", KUBE),
        ("kubectl config view --raw", KUBE),
        ('kubectl config rename-context "$UNSET_CTX" y', KUBE),
        # a computed API server may be any listed cluster, host or port
        ('kubectl -s "$UNSET_SRV" delete pod x', KUBE + NET),
        ('kubectl --server="$UNSET_SRV" delete pod x', KUBE + NET),
        ('helm --kube-apiserver "$UNSET_SRV" uninstall y', KUBE + NET),
        # HTTP clients: a URL, route or config the guard cannot read
        ('curl -X POST "$UNSET_URL"', NET),
        ("curl -K cfg https://dev.example.test/", NET),
        ("curl -X POST 'http://a b/'", NET),
        ("curl -X POST -x localhost https://dev.example.test/", NET),
        ('curl -X POST -x "$UNSET_PROXY" https://dev.example.test/', NET),
        ("wget --post-data=a -i urls.txt", NET),
        # database clients: no option is parsed
        ('psql "$UNSET_DSN"', NET),
        ("mysql --defaults-file=x.cnf", NET),
        ('psql -h db2.example.test "$UNSET_DSN"', NET),
        # text the guard does not read
        ("python3 -c 'import os; os.system(\"kubectl delete pod x\")'", KUBE + NET),
        ("a=(kubectl delete pod x); \"${a[@]}\"", KUBE + NET),
        (f"curl http://127.0.0.1:{PORT}/ && kubectl get pods 'unclosed", KUBE + NET),
        (f"curl -X POST http://127.0.0.1:{PORT}/ 'unclosed", NET)]

    def check(self, command, labels):
        decision = self.bash(command)
        self.assertEqual(decision, "ask" if labels else "allow", self.reason)
        for label in labels:
            self.assertIn(label, self.reason, command)

    def test_a_reason_that_cannot_tell_names_every_target_of_its_kind(self):
        for command, labels in self.CANNOT_TELL:
            with self.subTest(command=command):
                self.check(command, labels)

    def test_a_resolved_reason_names_its_own_target(self):
        for command, labels in self.RESOLVED:
            with self.subTest(command=command):
                self.check(command, labels)
                for other in set(self.KUBE + self.NET) - set(labels):
                    self.assertNotIn(other, self.reason, command)

    def test_one_run_that_may_read_two_kubeconfigs_names_both_contexts(self):
        second = self.base / "second"
        second.write_text("current-context: a-prod.example.test\n")
        self.check(f"KUBECONFIG={second}; kubectl delete pod x", [RO, self.PROD])

    def test_a_target_two_patterns_list_is_named_by_both(self):
        self.write_targets({"kube_contexts": [RO, "ro-*"], "hosts": ["*.ro.example.test", "a.*"]})
        self.check(f"kubectl --context {RO} delete pod x", [RO, "ro-*"])
        self.check("curl -X POST https://a.ro.example.test/", ["*.ro.example.test", "a.*"])

    def test_two_targets_one_pattern_lists_are_each_named(self):
        """A glob lists many targets: the ask names each one, not the pattern alone."""
        self.kubeconfig.write_text("current-context: b-prod.example.test\n")
        rows = (
            # The lane's repro: a --context and the current context, one pattern.
            ("kubectl --context a-prod.example.test delete pod x && kubectl delete pod y",
             ["a-prod.example.test", "b-prod.example.test", self.PROD]),
            ("kubectl --context a-prod.example.test delete pod x && helm uninstall y",
             ["a-prod.example.test", "b-prod.example.test", self.PROD]),
            ("helm --kube-context a-prod.example.test uninstall y; "
             "HELM_KUBECONTEXT=c-prod.example.test helm uninstall z",
             ["a-prod.example.test", "c-prod.example.test"]),
            ("curl -X POST https://a.ro.example.test/ https://b.ro.example.test/",
             ["a.ro.example.test", "b.ro.example.test", self.HOST]),
            ("curl -X POST -x proxy.ro.example.test https://dev.example.test/ && "
             "curl -X DELETE https://b.ro.example.test/",
             ["proxy.ro.example.test", "b.ro.example.test"]),
            ("psql -h a.ro.example.test; psql -h b.ro.example.test",
             ["a.ro.example.test", "b.ro.example.test", self.HOST]))
        for command, labels in rows:
            with self.subTest(command=command):
                self.check(command, labels)

    def test_a_target_the_command_does_not_show_is_not_printed(self):
        """A name from the environment stays out; the ask lists every target instead."""
        env = {"CTX": f"{SECRET}-prod.example.test", "HELM_KUBECONTEXT": f"{SECRET}-prod.example.test",
               "PGHOST": f"{SECRET}.ro.example.test"}
        for command, labels in (
                ('kubectl --context "$CTX" delete pod x', self.KUBE),
                ("helm uninstall y", self.KUBE),
                ("psql -c 'select 1'", self.NET)):
            with self.subTest(command=command):
                self.assertEqual(self.bash(command, env), "ask", self.reason)
                self.assertNotIn(SECRET, self.reason)
                for label in labels:
                    self.assertIn(label, self.reason)

    def test_every_part_of_a_random_line_has_its_targets_named(self):
        """Property: whatever parts share a line, the one ask holds each part's labels."""
        rng = random.Random(14740)
        pool = self.RESOLVED + self.CANNOT_TELL[:-4]  # the last four end or span the line
        for _ in range(40):
            parts = rng.sample(pool, rng.randint(2, 4))
            command = rng.choice(["; ", " && ", " || "]).join(c for c, _ in parts)
            with self.subTest(command=command):
                self.check(command, [label for _, labels in parts for label in labels])


WORK, PROD, HOBBY = "acme-dev", "acme-prod-*", "hobby"


class Aws(Base):
    """sd:15961: on a listed profile an AWS write or a secret read asks; a read passes."""
    targets = dict(Base.targets, aws_profiles=[WORK, PROD])

    def test_a_write_on_a_listed_profile_asks_and_names_it(self):
        self.assertEqual(self.bash(f"aws --profile {WORK} ec2 terminate-instances --instance-ids i-1"),
                         "ask")
        self.assertIn("`aws ec2 terminate-instances`", self.reason)
        self.assertIn(f"({WORK})", self.reason)
        self.table([
            ("aws ec2 run-instances --profile acme-prod-east --image-id ami-1", "ask"),
            (f"aws --profile={WORK} s3 rm s3://bucket/key", "ask"),
            (f"AWS_PROFILE={WORK} aws s3 cp a s3://bucket/a", "ask"),
            (f"export AWS_PROFILE={WORK}; aws sqs send-message --queue-url u --message-body b", "ask"),
            (f"env AWS_PROFILE={WORK} aws lambda invoke --function-name f out.json", "ask"),
            (f"AWS_DEFAULT_PROFILE={WORK} aws sns publish --topic-arn a --message m", "ask"),
            (f"rtk proxy aws --profile {WORK} iam create-user --user-name u", "ask"),
            (f"/opt/homebrew/bin/aws --profile {WORK} kms decrypt --ciphertext-blob fileb://x", "ask"),
            (f"timeout 60 aws --profile {WORK} cloudformation delete-stack --stack-name s", "ask"),
            (f"echo $(aws --profile {WORK} ec2 stop-instances --instance-ids i-1)", "ask"),
            (f"sh -c 'aws --profile {WORK} ec2 reboot-instances --instance-ids i-1'", "ask"),
            (f"echo i-1 | xargs aws --profile {WORK} ec2 terminate-instances --instance-ids", "ask"),
            (f"aws --profile {WORK} logs start-query --log-group-name g --query-string q", "ask"),
            (f"aws --profile {WORK} dynamodb execute-statement --statement s", "ask"),
            # Every profile the line names is judged: the guard does not pick one.
            (f"aws --profile {HOBBY} ec2 terminate-instances --profile {WORK}", "ask"),
            (f"aws --profile {WORK} ec2 terminate-instances --profile {HOBBY}", "ask")])

    def test_the_profile_of_the_environment_is_judged_and_not_printed(self):
        line = "aws ec2 terminate-instances --instance-ids i-1"
        self.assertEqual(self.bash(line, {"AWS_PROFILE": "acme-prod-east"}), "ask")
        self.assertNotIn("acme-prod-east", self.reason)
        self.assertIn(f"a profile the command does not show [listed as {PROD}]", self.reason)
        self.assertEqual(self.bash(line, {"AWS_DEFAULT_PROFILE": WORK}), "ask")
        # A flag beats the environment, and AWS_PROFILE beats AWS_DEFAULT_PROFILE.
        self.assertEqual(self.bash(f"aws --profile {HOBBY} ec2 terminate-instances", {"AWS_PROFILE": WORK}),
                         "allow")
        self.assertEqual(self.bash(line, {"AWS_PROFILE": HOBBY, "AWS_DEFAULT_PROFILE": WORK}), "allow")
        self.assertEqual(self.bash(f"AWS_PROFILE={WORK} {line}", {"AWS_PROFILE": HOBBY}), "ask")

    def test_only_what_the_aws_process_sees_names_its_profile(self):
        """Review of sd:15961: the walker's environment keeps a bare
        assignment and what a subshell set, which the aws process never
        sees, so a secret read on a listed profile passed. The guard
        takes the run's own prefix, a plain export that opens the line,
        or the inherited value; any other mention makes every profile
        the line names a candidate, or leaves the profile untold."""
        secret, remove = "aws secretsmanager get-secret-value --secret-id x", "aws s3 rm s3://bucket/key"
        self.table([
            (f"export AWS_PROFILE={WORK}; (AWS_PROFILE={HOBBY}); {secret}", "ask"),
            (f"export AWS_PROFILE={WORK}; (export AWS_PROFILE={HOBBY}); {remove}", "ask"),
            (f"AWS_PROFILE={HOBBY}; AWS_PROFILE={WORK} {remove}", "ask"),
            (f"export AWS_PROFILE={WORK}; unset AWS_PROFILE; {remove}", "ask"),
            (f"export AWS_PROFILE={HOBBY}; . ./env.sh; {remove}", "ask"),
            (f'X={HOBBY}; AWS_PROFILE=$X {remove}', "ask"),
            # An assignment held in another variable sets the profile once it is expanded.
            (f'setting=AWS_PROFILE={WORK}; env "$setting" {secret}', "ask"),
            (f'setting="AWS_PROFILE={WORK}"; export "$setting"; {secret}', "ask"),
            # An option may hold the name, so the name inside a longer word asks.
            (f"export AWS_PROFILE={HOBBY}; printf -vAWS_PROFILE %s {WORK}; {secret}", "ask"),
            # The run's own prefix, and an export that opens the line, are certain.
            (f"AWS_PROFILE={WORK}; AWS_PROFILE={HOBBY} {remove}", "allow"),
            (f"export AWS_PROFILE={HOBBY}; {remove}", "allow"),
            (f"export AWS_PROFILE={HOBBY} && {remove}", "allow"),
            (f"export AWS_PROFILE={HOBBY}; . ./env.sh; aws --profile {HOBBY} s3 rm s3://b/k", "allow")])
        # The session exports a listed profile.
        self.table([(f"AWS_PROFILE={HOBBY} {remove}", "allow"),
                    (f"env AWS_PROFILE={HOBBY} {remove}", "allow"),
                    (f"(AWS_PROFILE={HOBBY}); {remove}", "ask"),
                    (f"echo $(export AWS_PROFILE={HOBBY}); {remove}", "ask"),
                    # The CLI reads an empty --profile as none, so the session's holds.
                    ("aws --profile= s3 rm s3://b/k", "ask"), ("aws --profile '' s3 rm s3://b/k", "ask"),
                    (f"aws --profile '' {secret[4:]}", "ask"),
                    (f"aws --profile={HOBBY} --profile= s3 rm s3://b/k", "ask"),
                    (f"aws --profile={HOBBY} --prof= s3 rm s3://b/k", "ask"),
                    (f"AWS_PROFILE={HOBBY} rtk {remove}", "allow"),
                    (f"AWS_PROFILE={HOBBY} rtk proxy {remove}", "allow")], {"AWS_PROFILE": WORK})
        # `default` is listed, and no profile is set.
        self.write_targets({"aws_profiles": ["default"]})
        self.table([(f"AWS_PROFILE={HOBBY}; {secret}", "ask"),
                    (f"export AWS_PROFILE={HOBBY}; unset AWS_PROFILE; {secret}", "ask"),
                    (f"echo $(export AWS_PROFILE={HOBBY}); {secret}", "ask"),
                    (f"(export AWS_PROFILE={HOBBY}); {secret}", "ask"),
                    (f"AWS_PROFILE= {secret}", "ask"),
                    (f"AWS_PROFILE={HOBBY} {secret}", "allow"),
                    # env drops the prefix again.
                    (f"AWS_PROFILE={HOBBY} env -u AWS_PROFILE {remove}", "ask"),
                    (f"AWS_PROFILE={HOBBY} env -i {secret}", "ask"),
                    (f"AWS_PROFILE={HOBBY} 'env' -u AWS_PROFILE {remove}", "ask"),
                    (f"AWS_PROFILE={HOBBY} env '-i' {secret}", "ask"),
                    (f"AWS_PROFILE={HOBBY} env \\\n-i {remove}", "ask"),
                    (f"AWS_PROFILE={HOBBY} exec -c {remove}", "ask"),
                    (f"AWS_PROFILE={HOBBY} env '-i' sh -c '{remove}'", "ask"),
                    (f"export AWS_PROFILE={HOBBY}; env '-i' {remove}", "ask"),
                    (f"AWS_PROFILE={HOBBY} DIR=/opt/aws env '-i' {remove}", "ask"),
                    (f"AWS_PROFILE={HOBBY} DIR=/opt/aws exec -c {remove}", "ask"),
                    (f"export AWS_PROFILE={HOBBY}; env '-i' sh -c '{remove}'", "ask"),
                    (f"export AWS_PROFILE={HOBBY}; exec -c sh -c '{remove}'", "ask"),
                    (f"export AWS_PROFILE={HOBBY}; exec -c sh -c 'a\\ws s3 rm s3://b/k' # aws", "ask"),
                    (f"export AWS_PROFILE={HOBBY}; env '-i' sh -c 'a\"\"ws s3 rm s3://b/k' # aws", "ask"),
                    (f"AWS_PROFILE={HOBBY} command {remove}", "allow"),
                    (f"command -v aws && AWS_PROFILE={HOBBY} {remove}", "allow"),
                    (f"AWS_PROFILE={HOBBY} DIR=/opt/aws {remove}", "allow"),
                    (f"cd /tmp && AWS_PROFILE={HOBBY} timeout 30 {remove}", "allow"),
                    (f"export AWS_PROFILE={HOBBY}; {secret}", "allow")])
        # Nothing hands the session's profile to an aws that env or sudo starts bare.
        self.table([(f"env -i {remove}", "ask"), (f"env '-i' {remove}", "ask"),
                    (f"zsh -c 'unset -m \"AWS_*\"; {remove}'", "ask"), (f"unset -m 'AWS_*'; {remove}", "ask"),
                    (f"u\"\"nset -m 'AWS_*'; {remove}", "ask"), (f"command un\\set -m 'AWS_*'; {remove}", "ask"),
                    (f"unset 'AWS_'PROFILE; {remove}", "ask"),
                    (f"noglob u\"\"nset -m AWS_*; {remove}", "ask"), (f"repeat 1 unset -m 'AWS_*'; {remove}", "ask"),
                    (f"unset OTHER; {remove}", "allow"), ("aws s3 rm s3://bucket/unset-key", "allow"),
                    (f"'env' -i sh -c '{remove}'", "ask"), (f"sudo {remove}", "ask"), (remove, "allow")],
                   {"AWS_PROFILE": HOBBY})

    def test_an_abbreviated_option_is_read_as_the_cli_reads_it(self):
        """Review of sd:15961: the AWS CLI takes an unambiguous prefix of a
        long option, so `--with-decr` decrypted where only the whole
        flag asked. A prefix of two options the guard knows asks."""
        get = f"aws --profile {WORK} ssm get-parameter --name /x"
        self.table([(f"{get} --with-decr", "ask"), (f"{get} --with-d", "ask"), (f"{get} --w", "ask"),
                    (f"{get} --with-decryption", "ask"),
                    (f"{get} --cli-input-j file://x.json", "ask"),
                    (f"{get} --cli-inp=file://x.json", "ask"),
                    (f"{get} --cli-input-yaml=file://x.yaml", "ask"),
                    (f"{get} --c file://x", "ask"),
                    (f"{get} --no-with-decryption", "allow"), (f"{get} --no-with-decr", "allow"),
                    (f"{get} --out json", "allow"),
                    # --profile itself, with a space and with `=`.
                    (f"aws --prof {WORK} s3 rm s3://b/k", "ask"),
                    (f"aws --prof={WORK} s3 rm s3://b/k", "ask"),
                    (f"aws s3 rm s3://b/k --pro {WORK}", "ask"),
                    (f"aws s3 rm s3://b/k --p={WORK}", "ask"),
                    (f"aws --prof {HOBBY} s3 rm s3://b/k", "allow"),
                    (f"aws --profile {HOBBY} s3 rm s3://b/k --prof {WORK}", "ask"),
                    # An option before the operation takes its value as the whole one does.
                    (f"aws --profile {WORK} --reg us-east-1 ec2 describe-instances", "allow"),
                    (f"aws --profile {WORK} --reg=us-east-1 --no-pag ec2 describe-instances", "allow"),
                    (f"aws --profile {WORK} --reg describe-instances ec2 terminate-instances", "ask"),
                    (f"aws --profile {WORK} --c off ec2 describe-instances", "ask"),
                    (f"aws --profile {WORK} --no- ec2 describe-instances", "ask")])
        # A short form the CLI may read another way does not hide the session's profile.
        self.table([(f"aws s3 rm s3://b/k --p {HOBBY}", "ask"),
                    (f"aws --prof={HOBBY} s3 rm s3://b/k", "ask"),
                    (f"aws --profile {HOBBY} s3 rm s3://b/k", "allow")], {"AWS_PROFILE": WORK})

    def test_a_read_on_a_listed_profile_passes(self):
        self.table([(f"aws --profile {WORK} {rest}".rstrip(), "allow") for rest in (
            "ec2 describe-instances --instance-ids i-1", "s3 ls s3://bucket/", "sts get-caller-identity",
            "logs tail /group --since 1h", "logs filter-log-events --log-group-name g",
            "dynamodb scan --table-name t", "dynamodb batch-get-item --request-items file://x.json",
            "ec2 wait instance-running --instance-ids i-1", "ec2 help", "", "--version",
            "--region us-east-1 --output json ec2 describe-instances --query 'Reservations[].Instances[]'",
            "ec2 --no-paginate describe-vpcs", "s3api head-object --bucket b --key k",
            "cloudtrail lookup-events", "sso login", "ssm get-parameter --name /x",
            "ssm describe-parameters", "secretsmanager list-secrets",
            "secretsmanager describe-secret --secret-id x", 'ec2 describe-instances --instance-ids "$ID"')]
            + [("aws ec2 --region us-east-1 describe-vpcs --profile acme-prod-east", "allow"),
               # A read passes on every profile, so one the guard cannot tell passes too.
               ('aws --profile "$P" ec2 describe-instances', "allow")])

    def test_a_secret_read_on_a_listed_profile_asks(self):
        self.assertEqual(self.bash(f"aws --profile {WORK} secretsmanager get-secret-value --secret-id x"),
                         "ask")
        self.assertIn("may read a secret", self.reason)
        self.table([(f"aws --profile {WORK} {rest}", "ask") for rest in (
            "secretsmanager batch-get-secret-value --secret-id-list x",
            "ssm get-parameter --name /x --with-decryption",
            "ssm get-parameters-by-path --path / --cli-input-json file://x.json",
            'ssm get-parameter --name "$NAME"', "ecr get-login-password", "sts get-session-token",
            "eks get-token --cluster-name c", "ec2 get-password-data --instance-id i-1",
            "apigateway get-api-keys --include-values", "sso get-role-credentials --role-name r",
            "redshift get-cluster-credentials --db-user u", "configure export-credentials")])

    def test_another_profile_is_not_judged(self):
        self.table([(f"aws --profile {HOBBY} ec2 terminate-instances --instance-ids i-1", "allow"),
                    ("aws ec2 terminate-instances --instance-ids i-1", "allow"),
                    (f"AWS_PROFILE={HOBBY} aws s3 rm s3://bucket/key", "allow"),
                    (f"aws --profile {HOBBY} secretsmanager get-secret-value --secret-id x", "allow"),
                    ("aws --profile acme-development ec2 terminate-instances", "allow"),
                    # The kubeconfig rule still reads `aws` (sd:14690).
                    ("aws eks update-kubeconfig --name c && kubectl delete pod x", "ask"),
                    (f"aws --profile {HOBBY} s3 rm s3://b/k && kubectl get pods", "allow")])
        self.write_targets({"aws_profiles": ["default"]})
        self.table([("aws ec2 terminate-instances --instance-ids i-1", "ask"),
                    ("aws ec2 describe-instances", "allow"),
                    (f"aws --profile {HOBBY} ec2 terminate-instances", "allow"),
                    ("kubectl delete pod x", "allow")])

    def test_a_profile_or_operation_the_guard_cannot_tell_asks(self):
        self.assertEqual(self.bash('aws --profile "$P" ec2 terminate-instances --instance-ids i-1'), "ask")
        self.assertIn(f"any read-only profile ({WORK}, {PROD})", self.reason)
        self.table([
            ("AWS_PROFILE=$P aws s3 rm s3://bucket/key", "ask"),
            (f"aws --profile {WORK} $SVC describe-instances", "ask"),
            (f'aws --profile {WORK} ec2 "$OP"', "ask"),
            # An option the guard does not know may take the next word as its value.
            (f"aws ec2 --quer describe-instances terminate-instances --profile {WORK}", "ask"),
            (f"aws --prof {WORK} ec2 terminate-instances", "ask"),
            ('sh -c "aws $ARGS"', "ask"),
            ('aws "${ARGS[@]}"', "ask"),
            ("python3 -c \"import os; os.system('aws ec2 terminate-instances')\"", "ask"),
            (f"cat <<'X' | sh\naws --profile {WORK} ec2 terminate-instances\nX", "ask"),
            # The word in a name or in prose runs nothing.
            ("git commit -m 'fix the aws wrapper'", "allow"),
            ("git commit -F - <<'X'\nfix the aws wrapper\nX", "allow"),
            ("ls local-aws-setup ~/.aws", "allow"),
            ("python3 -m unittest discover -s local-aws-setup/tests", "allow")])

    def test_a_line_with_a_computed_word_runs_a_plain_read_or_asks(self):
        """The lane's review: the guard kept one word per variable and the last value the line gave it. A subshell's
        value stood for the shell's own, and the options a variable held were not options."""
        secret = "secretsmanager get-secret-value --secret-id x"
        self.table([
            (f'P={WORK}; (P={HOBBY}); aws --profile "$P" {secret}', "ask"),
            (f"P={WORK}; (P={HOBBY}); aws --profile=${{P}} {secret}", "ask"),
            (f"P={WORK}; (P={HOBBY}); AWS_PROFILE=$P aws {secret}", "ask"),
            (f'P={WORK}; (P={HOBBY}); sh -c "aws --profile $P {secret}"', "ask"),
            (f'FLAGS="--with-decryption --output json"; aws --profile {WORK} ssm get-parameter --name /x $FLAGS', "ask"),
            (f'O="--profile {WORK}"; aws {secret} $O', "ask"),
            (f'O="--output json --profile={WORK}"; aws {secret} $O', "ask"),
            (f'F=--profile; P={WORK}; (P={HOBBY}); aws $F "$P" {secret}', "ask"),
            (f'P={WORK}; (P={HOBBY}); aws "--profile" "$P" {secret}', "ask"),
            (f'P=cme-dev; (P=x); aws --profile a"$P" {secret}', "ask"),
            (f'O="--profile {WORK} s3 rm"; aws $O s3://b/k', "ask"),
            (f'O=--profile; P={WORK}; OPT="$O $P"; aws {secret} $OPT', "ask"),
            (f'A=--; B=with-decryption; F="$A$B --output json"; aws --profile {WORK} ssm get-parameter --name /x $F', "ask"),
            (f"O=rm; (O=ls); aws --profile {WORK} s3 $O s3://b/k", "ask"),
            (f"R='us-east-1 s3 rm'; aws --profile {WORK} --region $R list-x list-y", "ask"),
            # So a write with a computed word asks on any profile.
            (f"x=$(AWS_PROFILE={HOBBY} aws {secret})", "ask"),
            (f"F=/tmp/x; aws --profile {HOBBY} s3 cp $F s3://bucket/x", "ask"),
            # What the line does say still passes.
            (f"aws --profile {HOBBY} {secret}", "allow"),
            (f"aws --profile {HOBBY} s3 rm s3://bucket/x; echo $?", "allow"),
            (f'P={WORK}; aws --profile "$P" ec2 describe-instances', "allow"),
            (f'aws --profile {WORK} --region "$R" --no-cli-pager ec2 describe-instances --instance-ids $IDS', "allow"),
            (f"for b in $(aws --profile {WORK} s3 ls); do aws --profile {WORK} s3api head-bucket --bucket $b; done", "allow"),
            ('aws --version; echo "$HOME"', "allow"),
            (f"aws --profile {WORK} ssm get-parameter --name /x", "allow")])
        self.table([(f"aws --profile {WORK} ssm get-parameter --name /x $FLAGS", "ask"),
                    (f"aws {secret} $FLAGS", "ask")], {"FLAGS": f"--with-decryption --profile {WORK}"})
        # The lane's third review: braces, the words a runner adds, and a quote that does not end the operation.
        self.table([
            (f"aws --profile {WORK} ssm get-parameter --name /x {{--with-decryption,--no-cli-pager}}", "ask"),
            (f"echo --profile={WORK} | xargs -I{{}} aws {{}} s3 rm s3://b/k", "ask"),
            (f"echo --profile={WORK} | xargs -I{{}} aws {{}} {secret}", "ask"),
            (f"echo --profile={WORK} | xargs -I{{}} aws {{}} ssm get-parameter --name /x --with-decryption", "ask"),
            (f"echo --profile {WORK} s3 rm s3://b/k | xargs aws", "ask"),
            (f"echo --with-decryption | xargs aws --profile {WORK} ssm get-parameter --name /x", "ask"),
            (f'find . -name "--profile={WORK}" -exec aws {{}} s3 rm s3://b/k \\;', "ask"),
            (f'P=secret-value; (P=other); aws --profile {WORK} secretsmanager get-"$P" --secret-id x', "ask"),
            (f'P="secret-value --secret-id x"; (P=other); aws --profile {WORK} secretsmanager get-""$P', "ask"),
            (f"aws --profile {WORK} s3 ls | xargs -I{{}} aws --profile {WORK} s3 ls {{}}", "allow"),
            (f"aws --profile {WORK} ssm get-parameters --names /x --query 'Parameters[].{{n:Name,v:Version}}'", "allow"),
            (f'P={WORK}; sh -c "aws --profile {WORK} s3 ls"; echo "$P"', "allow"),
            ('aws --profile "$P" sns list-subscriptions-by-topic --topic-arn arn:aws:sns:us-east-1:123456789012:a', "allow")])
        # Each command is judged on its own words (sd:16000).
        self.table([
            (f"aws --profile {WORK} s3 ls && aws --profile {HOBBY} s3 cp a s3://bucket/a", "allow"),
            (f"aws --profile {WORK} ssm get-parameter --name /app--with", "allow")])

    def test_literal_backticks_in_an_option_of_aws_compute_nothing(self):
        """sd:16002: JMESPath and log queries write literals in backticks."""
        read = f"aws --profile {WORK} ssm get-parameters --names /x"
        ticks = "'Parameters[?Type==`String`]'"
        self.table([
            (f"{read} --query {ticks}", "allow"), (f"{read} --query={ticks}", "allow"),
            (f"aws --profile {HOBBY} ec2 run-instances --query {ticks}", "allow"),
            (f"aws --profile {HOBBY} logs start-query --query-string 'fields `a b`'", "allow"),
            # The value alone is literal: a write, a secret or a live backtick asks.
            (f"aws --profile {WORK} ec2 run-instances --query {ticks}", "ask"),
            (f"{read} --with-decryption --query {ticks}", "ask"),
            (f'{read} --query "Parameters[?Type==`cat f`]"', "ask"),
            (f"{read} --query {ticks} `cat f`", "ask"),
            (f"{read} --query {ticks} $FLAGS", "ask"),
            # Text another command, a shell or a comment holds is no value of aws.
            (f"eval 'export `cat f`'; aws s3 rm s3://b/k --query {ticks}", "ask"),
            (f"eval --query 'export `cat f`'; aws s3 rm s3://b/k --query {ticks}", "ask"),
            (f"# --query '\nexport `cat f` #'\naws s3 rm s3://b/k --query {ticks}", "ask"),
            (f"eval {read} --query {ticks}", "ask"),
            ("eval : aws --x 'a;export `cat f`'; aws s3 rm s3://b/k", "ask"),
            (f'sh -c "{read} --query {ticks}"', "ask")])

    def test_braces_are_judged_in_the_shell_that_expands_them(self):
        """sd:16002: the quoted query inside a wrapper's string read as a brace expansion."""
        read = f"aws --profile {WORK} ssm get-parameters --names /x"
        self.table([
            (f"sh -c \"{read} --query 'Parameters[].{{n:Name,v:Version}}'\"", "allow"),
            (f"rtk proxy bash -lc \"{read} --query 'Parameters[].{{n:Name,v:Version}}'\"", "allow"),
            (f"sh -c \"aws --profile {WORK} ec2 run-instances --query 'x.{{a:A,b:B}}'\"", "ask"),
            (f"sh -c \"{read} --with-decryption --query 'x.{{a:A,b:B}}'\"", "ask"),
            (f"sh -c \"{read} {{--with-decryption,--no-cli-pager}}\"", "ask"),
            (f"sh -c \"{read} \\' {{--with-decryption,--no-cli-pager}} \\'\"", "ask"),
            (f"sh -c \"{read} # '\n{read} {{--with-decryption,--no-cli-pager}} #'\"", "ask"),
            # eval joins its words and strips the quotes, so the braces expand.
            (f"eval {read} '{{--with-decryption,--no-cli-pager}}'", "ask"),
            (f"eval eval \"{read} '{{--with-decryption,--no-cli-pager}}'\"", "ask"),
            (f"eval eval \"env '{{A=b,AWS_''PROFILE={WORK}}}' aws s3 rm s3://b/k\"", "ask"),
            (f"a\\ws{read[3:]} {{--with-decryption,--no-cli-pager}}; kubectl version", "ask"),
            # What eval sets stays for the next command; a brace of another program computes nothing.
            (f"eval eval \": aws ';export AWS_{{PROFILE={WORK},X=y}}'\"; aws s3 rm s3://b/k", "ask"),
            (f"eval 'export AWS_{{PROFILE={WORK},X=y}}'; aws s3 rm s3://b/k", "ask"),
            (f"sh -c 'mkdir -p {{a,b}}'; aws --profile {HOBBY} s3 rm s3://b/k", "allow")])

    def test_a_read_in_backticks_passes(self):
        """sd:16002: the closing backtick ends the operation as a space does."""
        self.table([
            (f"ids=`aws --profile {WORK} ec2 describe-instances`", "allow"),
            (f"echo `aws --profile {WORK} s3 ls` done", "allow"),
            (f"ids=`aws --profile {WORK} ec2 terminate-instances`", "ask"),
            (f"x=`aws --profile {WORK} secretsmanager get-secret-value`", "ask"),
            (f"ids=`aws --profile {WORK} s3 ls`; aws --profile {WORK} ec2 describe-instances --instance-ids $ids", "allow"),
            # A read that prints nothing leaves the next word as the command, which the walker does not read.
            (f"`aws s3 ls` eval 'aws --profile {WORK} s3 rm s3://b/k'", "ask"),
            (f"ids=`aws s3 ls`; $ids sh -c 'aws --profile {WORK} ssm get-parameter --name /x --with-decryption'", "ask"),
            (f"ids=`aws s3 ls`; trap 'aws --profile {WORK} s3 rm s3://b/k' EXIT", "ask"),
            # An opening one computes the rest of the operation.
            (f"aws --profile {WORK} secretsmanager get-`cat f` --secret-id x", "ask"),
            (f"aws --profile {WORK} ec2 describe-instances`cat f`", "ask")])

    def test_unset_as_an_argument_of_git_config_drops_no_profile(self):
        """sd:16002: `git config unset` changes no variable of the shell."""
        remove = "aws s3 rm s3://bucket/key"
        lines = [f"git config unset user.email; {remove}", f"git -C /tmp config unset user.email; {remove}",
                 f"rtk git config unset user.email && {remove}"]
        self.table([(line, "allow") for line in lines] + [
            (f"git config unset user.email; aws --profile {WORK} s3 ls", "allow"),
            (f"git config unset user.email; unset -m 'AWS_*'; {remove}", "ask"),
            (f"config=1; repeat config unset -m 'AWS_*'; {remove}", "ask"),
            (f"git config unset AWS_PROFILE; {remove}", "ask"),
            (f"builtin unset -m 'AWS_*'; {remove}", "ask")], {"AWS_PROFILE": HOBBY})
        self.table([(line, "ask") for line in lines], {"AWS_PROFILE": WORK})
        # A word that holds the name keeps asking, the safe side.
        self.table([("aws s3 rm s3://bucket/MY_AWS_PROFILE_BACKUP", "ask")])


class AwsUnlisted(Base):
    def test_a_machine_that_lists_no_profile_judges_no_aws_line(self):
        self.table([(f"aws --profile {WORK} ec2 terminate-instances --instance-ids i-1", "allow"),
                    ('aws --profile "$P" ec2 terminate-instances', "allow"),
                    ('sh -c "aws $ARGS"', "allow"),
                    ("python3 -c \"import os; os.system('aws ec2 terminate-instances')\"", "allow")])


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

    def test_a_computed_api_server_asks_when_only_hosts_are_listed(self):
        self.assertEqual(self.bash('kubectl -s "$UNSET_SRV" delete pod x'), "ask")
        self.assertIn("*.ro.example.test", self.reason)


class Overlay(Base):
    def test_a_broken_overlay_refuses_guarded_commands_only(self):
        self.write_targets("{not json")
        self.assertEqual(self.bash("kubectl get pods"), "ask")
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
        for data in ({"aws_profiles": [""]}, {"aws_profiles": "acme-dev"}, {"aws_profiles": [1]}):
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    readonly_guard.validate(data)
        self.assertEqual(readonly_guard.validate({"ports": [1, 65535], "hosts": ["Ä.example.test"]}),
                         {"kube_contexts": [], "hosts": ["ä.example.test"], "ports": [1, 65535],
                          "aws_profiles": []})
        for text in ("1e309", "[" * 5000 + "]" * 5000):
            self.write_targets(text)
            self.assertEqual(self.bash("kubectl get pods"), "ask")

    def test_the_example_holds_every_key_and_no_real_profile(self):
        import readonly_guard
        example = json.loads((HERE / "readonly-targets.json.example").read_text())
        # The file's own keys: validate fills a missing one with an empty list.
        self.assertEqual(sorted(example), sorted(readonly_guard.KEYS))
        readonly_guard.validate(example)
        for key in readonly_guard.KEYS:
            self.assertTrue(example[key], key)
        for name in example["aws_profiles"]:
            self.assertTrue(name.startswith("change-me"), name)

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
                self.assertIn(self.bash(command), ("allow", "ask"))
        self.table([("", "allow"),
                    ("kubectl \\\n  delete pod x", "ask"),
                    ("kubectl 'delete' pod x", "ask"),
                    ("kubectl \"get\" pods", "allow"),
                    ("kubectl delete 'pod x", "ask"),
                    ("kubectl get pods " + "x " * 20000, "allow"),
                    ("kubectl " + "get " * 20000, "allow"),
                    ("kubectl delete pod " + "ü" * 5000, "ask"),
                    ("echo $(" * 400 + "kubectl delete pod x" + ")" * 400, "ask"),
                    ("echo $(" * 1000 + "kubectl get pods" + ")" * 1000, "ask")])


if __name__ == "__main__":
    unittest.main()
