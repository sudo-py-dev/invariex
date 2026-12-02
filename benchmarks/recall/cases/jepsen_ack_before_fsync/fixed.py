from invariex.checker import ConcurrencyModel, Fault

def on_crash(s, t):
    if s["acked"] and not s["durable"]:
        s["lost_ack"] = 1
    return s


MODEL = ConcurrencyModel(
    "ack_before_fsync",
    {"buffered": 0, "acked": 0, "durable": 0, "lost_ack": 0},
    [("buffer", lambda s, t: {**s, "buffered": 1}), ("fsync", lambda s, t: {**s, "durable": 1}), ("ack", lambda s, t: {**s, "acked": 1})],
    lambda s: not s["lost_ack"],
    threads=1,
    max_crashes=1,
    on_crash=on_crash,
)
