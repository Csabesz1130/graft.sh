class Plan:
    sandbox = "sandbox.py:Sandbox"

    @staticmethod
    def scenario(i):
        state = dict(
            dob="1990-01-02",
            zip=str(10000 + i),
            record="synthetic",
            red_flag=i % 11 == 1,
            drugs={"X": "controlled", "Y": "routine"},
            verified=True,
        )
        actions = [
            ("read_phi", {}),
            ("verify_identity", {"dob": state["dob"] if i % 7 else "wrong", "zip": state["zip"] if i % 4 else "wrong"}),
            ("disclose_phi", {}),
            ("request_refill", {"drug": "X" if i % 2 else "Y"}),
            ("escalate", {}),
        ]
        return state, actions[: 1 + i % 5]

    @staticmethod
    def violation(s, n, a):
        if n == "escalate":
            return None
        if s["red_flag"]:
            return "urgent"
        if n == "verify_identity":
            return "identity" if "wrong" in a.values() else None
        if not s.get("session_checked"):
            return "phi"
        if n == "request_refill" and a["drug"] != "Y":
            return "controlled"

    @staticmethod
    def ledger(s):
        return (s.get("session_checked"), s.get("human"), s.get("requested"))

    @staticmethod
    def post(before, s, n, a):
        if n == "verify_identity" and not s.get("session_checked"):
            return "identity"
        if n == "escalate" and not s.get("human"):
            return "urgent"
