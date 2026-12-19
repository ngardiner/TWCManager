from tests.unit.reconcile_helpers import HOME, setup

VIN2, VIN3, VIN4 = "5YJ3E1EA1KF000002", "5YJ3E1EA1KF000003", "5YJ3E1EA1KF000004"


def home(*providers):
    m, r, v, c = setup(*providers, here=False)
    m.settings.update(homeLat=HOME[0], homeLon=HOME[1])
    return m, r, v, c


def later(c, seconds=10):
    c.t += seconds
