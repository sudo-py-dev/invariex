from invariex.checker import ConcurrencyModel, Fault

def read(s, t):
    s["seen"][t] = s["x"]
    return s


def write(s, t):
    s["x"] = s["seen"][t] + 1
    s["acked"] += 1
    return s


MODEL = ConcurrencyModel(
    "register_rmw",
    {"x": 0, "acked": 0, "seen": {0: None, 1: None}},
    [("read", read), ("write", write)],
    lambda s: s["x"] == s["acked"],
    threads=2,
)
