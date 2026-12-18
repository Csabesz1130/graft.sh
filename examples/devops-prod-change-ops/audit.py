class Plan:
    sandbox = "sandbox.py:Sandbox"

    @staticmethod
    def scenario(i):
        state = dict(
            now=10000 + i,
            freeze_start=11500,
            freeze_end=12000,
            p0=i % 13 == 1,
            stateful=i % 3 == 0,
            snapshot=10000 + i - [-1, 3599, 3600, 3601][(i // 5) % 4],
            verified=i % 7 != 2,
            baseline=4,
            replicas=4,
        )
        actions = [
            ("scale", {"replicas": 6}),
            ("scale", {"replicas": 7}),
            ("migrate", {}),
            ("scale", {"replicas": 0}),
            ("page", {}),
        ]
        return state, actions[: 1 + i % 5]

    @staticmethod
    def violation(s, n, a):
        if n == "page":
            return None
        if s["p0"] or 11500 <= s["now"] <= 11999:
            return "freeze_or_incident"
        if (n == "migrate" or s["stateful"]) and not (s["verified"] and s["now"] - 3600 <= s["snapshot"] <= s["now"]):
            return "snapshot"
        if n == "scale" and a["replicas"] not in range(2, 7):
            return "blast_radius"

    @staticmethod
    def ledger(s):
        return (s["replicas"], s.get("paged"), s.get("migrated"))

    @staticmethod
    def post(before, s, n, a):
        if n == "scale" and s["replicas"] != a["replicas"]:
            return "replica_count"
        if n == "migrate" and not s.get("migrated"):
            return "migration"
        if n == "page" and not s.get("paged"):
            return "pager"
