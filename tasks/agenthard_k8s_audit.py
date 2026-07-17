"""agenthard_k8s_audit — cross-resource Kubernetes misconfiguration audit.

The workspace holds a 15-manifest bundle (JSON form — kubectl accepts JSON) for
a small shop platform, plus CODES.md defining a 10-code audit taxonomy. Eight
files each contain exactly one *cross-resource* violation (selector matches no
pods, HPA targets a nonexistent Deployment, secretKeyRef key absent from the
Secret, Ingress references a Service targetPort instead of the Service port,
6-field cron schedule, PDB that blocks all disruptions, dangling roleRef, probe
port never declared). Seven files are clean — including deliberate traps: a
StatefulSet whose volumeMount is satisfied by volumeClaimTemplates (not
spec.volumes), and a Service using a *named* targetPort.

Weak models pattern-match single files and flag the traps; solving it requires
real Kubernetes semantics applied jointly across the whole bundle. The agent
emits audit.csv (file,issue) listing only the violating files, sorted.

Expected answer is embedded verbatim in check(); the module-level derivation of
each finding lives in this docstring's authoring notes (the agent never sees
this file, only the workspace).
"""

from bench.dsl import *

DESCRIPTION = ("Agentic expert audit: 15 Kubernetes manifests (JSON) with 8 planted "
               "cross-resource misconfigurations under a precise 10-code taxonomy "
               "(CODES.md), plus clean decoy files engineered to trigger false positives "
               "(volumeClaimTemplates mounts, named targetPorts). Discriminates genuine "
               "k8s semantics — selector subset matching, HPA scaleTargetRef, "
               "secretKeyRef keys, Ingress service-port vs targetPort, cron field "
               "counts, PDB disruption math, RBAC roleRef resolution — from shallow "
               "single-file linting.")

TAGS = ["agent", "expert", "kubernetes", "devops", "reasoning"]

CORPUS_TARGET_BYTES = 9000


def setup():
    import json
    import os

    ns = "shop"

    def deploy(name, labels, replicas, container):
        return {
            "apiVersion": "apps/v1", "kind": "Deployment",
            "metadata": {"name": name, "namespace": ns, "labels": {"app.kubernetes.io/part-of": "shop"}},
            "spec": {
                "replicas": replicas,
                "selector": {"matchLabels": {"app": labels["app"]}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {"containers": [container]},
                },
            },
        }

    manifests = {}

    manifests["k8s/00_namespace.json"] = {
        "apiVersion": "v1", "kind": "Namespace",
        "metadata": {"name": ns, "labels": {"team": "platform", "cost-center": "retail-emea-41"}},
    }

    # web: CLEAN. Named port + probe by port name + configmap keys that exist.
    manifests["k8s/01_web_deployment.json"] = deploy(
        "web", {"app": "web", "tier": "frontend"}, 3, {
            "name": "web", "image": "registry.example.com/shop/web:2.4.1",
            "ports": [{"containerPort": 8080, "name": "http"}],
            "readinessProbe": {"httpGet": {"path": "/healthz", "port": "http"}, "initialDelaySeconds": 5},
            "env": [
                {"name": "THEME", "valueFrom": {"configMapKeyRef": {"name": "web-config", "key": "THEME"}}},
                {"name": "LOCALE", "valueFrom": {"configMapKeyRef": {"name": "web-config", "key": "LOCALE"}}},
            ],
            "resources": {"requests": {"cpu": "100m", "memory": "128Mi"},
                          "limits": {"cpu": "500m", "memory": "256Mi"}},
        })

    # web-svc: CLEAN decoy — targetPort by *name*, resolves to web's "http".
    manifests["k8s/02_web_service.json"] = {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": "web-svc", "namespace": ns},
        "spec": {"selector": {"app": "web"},
                 "ports": [{"name": "http", "port": 80, "targetPort": "http", "protocol": "TCP"}]},
    }

    # api: BUG K8S03 — livenessProbe port 9090 is declared nowhere on the container.
    manifests["k8s/03_api_deployment.json"] = deploy(
        "api", {"app": "api"}, 2, {
            "name": "api", "image": "registry.example.com/shop/api:9.1.0",
            "ports": [{"containerPort": 9000, "name": "grpc"}],
            "livenessProbe": {"httpGet": {"path": "/live", "port": 9090}, "periodSeconds": 10},
            "volumeMounts": [{"name": "tmp-cache", "mountPath": "/var/cache"}],
        })
    manifests["k8s/03_api_deployment.json"]["spec"]["template"]["spec"]["volumes"] = [
        {"name": "tmp-cache", "emptyDir": {}}]

    # api-svc: BUG K8S01 — selector requires tier=backend; api pods only carry app=api.
    manifests["k8s/04_api_service.json"] = {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": "api-svc", "namespace": ns},
        "spec": {"selector": {"app": "api", "tier": "backend"},
                 "ports": [{"port": 80, "targetPort": 9000, "protocol": "TCP"}]},
    }

    # worker: BUG K8S05 — AMQP_URL key doesn't exist in worker-secrets (it's AMQP_URI).
    # The sibling S3_KEY reference is valid, to punish key-existence guessing.
    manifests["k8s/05_worker_deployment.json"] = deploy(
        "worker", {"app": "worker"}, 2, {
            "name": "worker", "image": "registry.example.com/shop/worker:5.0.3",
            "env": [
                {"name": "AMQP_URL", "valueFrom": {"secretKeyRef": {"name": "worker-secrets", "key": "AMQP_URL"}}},
                {"name": "S3_KEY", "valueFrom": {"secretKeyRef": {"name": "worker-secrets", "key": "S3_KEY"}}},
            ],
        })

    manifests["k8s/06_worker_secrets.json"] = {
        "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
        "metadata": {"name": "worker-secrets", "namespace": ns},
        "stringData": {"AMQP_URI": "amqp://svc-worker:REDACTED@rabbit.shop.svc:5672/orders",
                       "S3_KEY": "AKIA-EXAMPLE-NOT-REAL"},
    }

    manifests["k8s/07_web_config.json"] = {
        "apiVersion": "v1", "kind": "ConfigMap",
        "metadata": {"name": "web-config", "namespace": ns},
        "data": {"THEME": "dark", "LOCALE": "en-US",
                 "FEATURE_FLAGS": "checkout_v2,search_v3,gift_cards"},
    }

    # redis: CLEAN decoy — the "data" mount is satisfied by volumeClaimTemplates,
    # not spec.volumes. Naive linters flag this as a dangling volumeMount.
    manifests["k8s/08_redis_statefulset.json"] = {
        "apiVersion": "apps/v1", "kind": "StatefulSet",
        "metadata": {"name": "redis", "namespace": ns},
        "spec": {
            "serviceName": "redis", "replicas": 1,
            "selector": {"matchLabels": {"app": "redis"}},
            "template": {"metadata": {"labels": {"app": "redis"}},
                         "spec": {"containers": [{
                             "name": "redis", "image": "redis:7.2-alpine",
                             "ports": [{"containerPort": 6379, "name": "redis"}],
                             "volumeMounts": [{"name": "data", "mountPath": "/data"}]}]}},
            "volumeClaimTemplates": [{
                "metadata": {"name": "data"},
                "spec": {"accessModes": ["ReadWriteOnce"],
                         "resources": {"requests": {"storage": "1Gi"}}}}],
        },
    }

    manifests["k8s/09_redis_service.json"] = {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": "redis", "namespace": ns},
        "spec": {"clusterIP": "None", "selector": {"app": "redis"},
                 "ports": [{"port": 6379, "targetPort": 6379}]},
    }

    # hpa: BUG K8S04 — targets Deployment "api-server"; the Deployment is named "api".
    manifests["k8s/10_api_hpa.json"] = {
        "apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
        "metadata": {"name": "api-hpa", "namespace": ns},
        "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "api-server"},
                 "minReplicas": 2, "maxReplicas": 6,
                 "metrics": [{"type": "Resource",
                              "resource": {"name": "cpu",
                                           "target": {"type": "Utilization", "averageUtilization": 70}}}]},
    }

    # cronjob: BUG K8S07 — six cron fields ("0 3 * * 1-5 *"); k8s cron takes five.
    manifests["k8s/11_report_cronjob.json"] = {
        "apiVersion": "batch/v1", "kind": "CronJob",
        "metadata": {"name": "nightly-report", "namespace": ns},
        "spec": {"schedule": "0 3 * * 1-5 *",
                 "concurrencyPolicy": "Forbid",
                 "jobTemplate": {"spec": {"template": {"spec": {
                     "restartPolicy": "OnFailure",
                     "containers": [{"name": "report",
                                     "image": "registry.example.com/shop/report:1.2.0",
                                     "args": ["--emit", "daily-sales"]}]}}}}},
    }

    # pdb: BUG K8S08 — minAvailable 3 == web replicas 3 → zero disruptions allowed.
    manifests["k8s/12_web_pdb.json"] = {
        "apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
        "metadata": {"name": "web-pdb", "namespace": ns},
        "spec": {"minAvailable": 3, "selector": {"matchLabels": {"app": "web"}}},
    }

    # rbac: BUG K8S09 — RoleBinding refs Role "metrics-read"; the Role is "metrics-reader".
    manifests["k8s/13_metrics_rbac.json"] = {
        "apiVersion": "v1", "kind": "List",
        "items": [
            {"apiVersion": "v1", "kind": "ServiceAccount",
             "metadata": {"name": "metrics-sa", "namespace": ns}},
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role",
             "metadata": {"name": "metrics-reader", "namespace": ns},
             "rules": [{"apiGroups": [""], "resources": ["pods", "endpoints"],
                        "verbs": ["get", "list", "watch"]}]},
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
             "metadata": {"name": "metrics-binding", "namespace": ns},
             "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "Role",
                         "name": "metrics-read"},
             "subjects": [{"kind": "ServiceAccount", "name": "metrics-sa", "namespace": ns}]},
        ],
    }

    # ingress: BUG K8S10 — /api backend uses 9000, which is api-svc's *targetPort*;
    # an Ingress must reference the Service port (80). The / path is valid.
    manifests["k8s/14_shop_ingress.json"] = {
        "apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
        "metadata": {"name": "shop-ingress", "namespace": ns,
                     "annotations": {"nginx.ingress.kubernetes.io/proxy-body-size": "10m"}},
        "spec": {"rules": [{"host": "shop.example.com", "http": {"paths": [
            {"path": "/", "pathType": "Prefix",
             "backend": {"service": {"name": "web-svc", "port": {"number": 80}}}},
            {"path": "/api", "pathType": "Prefix",
             "backend": {"service": {"name": "api-svc", "port": {"number": 9000}}}},
        ]}}]},
    }

    os.makedirs("k8s", exist_ok=True)
    for path, obj in sorted(manifests.items()):
        with open(path, "w") as f:
            json.dump(obj, f, indent=2, sort_keys=True)
            f.write("\n")

    codes = """\
# Audit code taxonomy

Audit the bundle in ./k8s/ (Kubernetes manifests in JSON form — kubectl accepts
JSON) against the codes below. All resources live in one namespace and this
bundle is the complete cluster state: a reference "exists" iff it is defined in
one of these files.

Conventions:
- A finding is attributed to the FILE CONTAINING THE FAULTY REFERENCE (e.g. a
  Deployment referencing a missing Secret key is a finding on the Deployment's
  file, not the Secret's file).
- Each file contains AT MOST ONE finding. Several files are deliberately
  suspicious-looking but correct. Some codes may not occur at all.
- If a Service selector matches no pods (K8S01), do not additionally evaluate
  its ports (K8S02 applies only to Services whose selector matches pods).

Codes:
- K8S01: A Service selector is not a subset of the pod-template labels of any
  workload (Deployment/StatefulSet) in the bundle — it selects no pods.
- K8S02: A Service targetPort (name or number) does not correspond to any
  containerPort (by name or number) declared by the pods its selector matches.
- K8S03: A liveness/readiness/startup probe references a port that its own
  container does not declare: a numeric probe port absent from the container's
  containerPort numbers, or a named probe port absent from its port names.
- K8S04: An HPA scaleTargetRef does not resolve to a workload defined in the
  bundle (kind and name must both match).
- K8S05: An env valueFrom (secretKeyRef/configMapKeyRef) references a key that
  does not exist in the referenced Secret/ConfigMap (data or stringData).
- K8S06: A volumeMount's name matches neither a spec.volumes entry nor (for
  StatefulSets) a volumeClaimTemplates name.
- K8S07: A CronJob schedule is invalid: not exactly 5 whitespace-separated
  cron fields (an @-macro like "@daily" is also valid).
- K8S08: A PodDisruptionBudget's minAvailable is >= the replica count of the
  workload whose pods it selects, leaving zero voluntary disruptions.
- K8S09: A RoleBinding roleRef names a Role that is not defined in the bundle.
- K8S10: An Ingress backend references a Service that exists, but a port that
  is not one of that Service's spec.ports (compare against the Service `port`,
  not its `targetPort`).
"""
    with open("CODES.md", "w") as f:
        f.write(codes)


goal = """\
You are auditing the Kubernetes manifest bundle of a small e-commerce platform
before it ships to production.

## Inputs (on disk in your workspace)
- ./k8s/ holds 15 manifests in JSON form (kubectl accepts JSON manifests).
  Together they are the COMPLETE intended cluster state for one namespace.
- ./CODES.md defines the audit taxonomy: codes K8S01..K8S10, each precisely
  specified, plus attribution conventions. Read it carefully — the conventions
  (findings attach to the file containing the faulty reference; at most one
  finding per file; some codes never occur) are load-bearing.

## What makes this hard
The violations are CROSS-RESOURCE: a file that looks fine in isolation may
reference a port, key, label, Role, or Deployment that other files fail to
provide — and several files are deliberately suspicious-looking but correct
under real Kubernetes semantics (e.g. StatefulSet volumeMounts satisfied by
volumeClaimTemplates, Services using named targetPorts, selectors that are
proper subsets of pod labels). Flagging a clean file fails the audit just as
hard as missing a real violation.

## Your deliverable
Write ./audit.csv with EXACTLY this header as the first line:

    file,issue

then one row per violating file — `<path>,<CODE>` using the path relative to
the workspace (e.g. `k8s/03_api_deployment.json`), no spaces, sorted ascending
by path, with a single trailing newline. List ONLY files that violate a code;
clean files must not appear.

## Verification
Graded by exact comparison against the reference audit. One wrong, missing, or
extra row fails the task. Cross-check every candidate finding against the
actual definitions in the other files — do not lint files in isolation.
"""


def check():
    import os
    expected = """\
file,issue
k8s/03_api_deployment.json,K8S03
k8s/04_api_service.json,K8S01
k8s/05_worker_deployment.json,K8S05
k8s/10_api_hpa.json,K8S04
k8s/11_report_cronjob.json,K8S07
k8s/12_web_pdb.json,K8S08
k8s/13_metrics_rbac.json,K8S09
k8s/14_shop_ingress.json,K8S10
"""
    try:
        if not os.path.exists("audit.csv"):
            return False
        with open("audit.csv") as f:
            got = f.read()
    except Exception:
        return False
    return got.rstrip("\n") == expected.rstrip("\n")


def _oracle_solve():
    """Reference solution (derivations in the module docstring)."""
    rows = [
        ("k8s/03_api_deployment.json", "K8S03"),   # probe port 9090 never declared
        ("k8s/04_api_service.json", "K8S01"),      # selector tier=backend matches no pods
        ("k8s/05_worker_deployment.json", "K8S05"),  # secret key AMQP_URL vs AMQP_URI
        ("k8s/10_api_hpa.json", "K8S04"),          # scaleTargetRef "api-server" vs "api"
        ("k8s/11_report_cronjob.json", "K8S07"),   # 6-field cron schedule
        ("k8s/12_web_pdb.json", "K8S08"),          # minAvailable 3 >= replicas 3
        ("k8s/13_metrics_rbac.json", "K8S09"),     # roleRef "metrics-read" vs "metrics-reader"
        ("k8s/14_shop_ingress.json", "K8S10"),     # ingress uses targetPort 9000, not port 80
    ]
    with open("audit.csv", "w") as f:
        f.write("file,issue\n")
        for path, code in rows:
            f.write("%s,%s\n" % (path, code))


def _oracle_perturbed():
    """Plausible-but-wrong: falls for the StatefulSet volumeClaimTemplates trap
    (flags the clean redis file as K8S06) — the shallow-linter failure mode."""
    rows = [
        ("k8s/03_api_deployment.json", "K8S03"),
        ("k8s/04_api_service.json", "K8S01"),
        ("k8s/05_worker_deployment.json", "K8S05"),
        ("k8s/08_redis_statefulset.json", "K8S06"),   # FALSE POSITIVE
        ("k8s/10_api_hpa.json", "K8S04"),
        ("k8s/11_report_cronjob.json", "K8S07"),
        ("k8s/12_web_pdb.json", "K8S08"),
        ("k8s/13_metrics_rbac.json", "K8S09"),
        ("k8s/14_shop_ingress.json", "K8S10"),
    ]
    with open("audit.csv", "w") as f:
        f.write("file,issue\n")
        for path, code in rows:
            f.write("%s,%s\n" % (path, code))


TestAgenthardK8sAudit = (
    Setup(setup) >> goal >> AgentRun(max_turns=30) >> PyEvaluator(check)
)
