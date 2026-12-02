from invariex.checker import ConcurrencyModel, Fault

def cas(s, t):
    s["x"] += 1
    s["acked"] += 1
    return s


MODEL = ConcurrencyModel(
    "register_cas",
    {"x": 0, "acked": 0},
    [("cas", cas)],
    lambda s: s["x"] == s["acked"],
    threads=2,
)
