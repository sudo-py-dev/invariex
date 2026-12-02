from invariex.checker import ConcurrencyModel, Fault

def write(s, t):
    # fix: commit only once a majority has it, so any later leader has it too
    for k in s["copies"]:
        s["copies"][k] += 1
    s["wrote"] = 1
    return s


def start_read(s, t):
    s["started_after_write"] = s["wrote"]
    return s


def read(s, t):
    s["got"] = s["copies"][s["leader"]]
    return s


def elect(s):
    s["leader"] = "B"
    return s


MODEL = ConcurrencyModel(
    "stale_read",
    {
        "copies": {"A": 0, "B": 0},
        "leader": "A",
        "believed": "A",
        "wrote": 0,
        "started_after_write": 0,
        "got": None,
    },
    [],
    lambda s: not (s["started_after_write"] and s["got"] == 0),
    threads=2,
    programs=[[("write", write)], [("start_read", start_read), ("read", read)]],
    faults=[Fault("leader_change", elect)],
)
