from invariex.checker import ConcurrencyModel, Fault

def _acq(name):
    return (f"lock_{name}", lambda s, t: {**s, name: t}, lambda s, t: s[name] is None)


def _rel(name):
    return (f"unlock_{name}", lambda s, t: {**s, name: None})


MODEL = ConcurrencyModel(
    "lock_order",
    {"A": None, "B": None},
    [],
    lambda s: True,
    threads=2,
    programs=[
        [_acq("A"), _acq("B"), _rel("B"), _rel("A")],
        [_acq("A"), _acq("B"), _rel("B"), _rel("A")],
    ],
)
