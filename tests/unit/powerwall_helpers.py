import copy


def _w(fromDow, toDow, fromHour, toHour):
    return {
        "fromDayOfWeek": fromDow,
        "toDayOfWeek": toDow,
        "fromHour": fromHour,
        "fromMinute": 0,
        "toHour": toHour,
        "toMinute": 0,
    }


# A real site's tariff_content_v2 (Duke), as site_info returned it on 2026-10-29
DUKE = {
    "seasons": {
        "Summer": {
            "fromMonth": 10,
            "fromDay": 1,
            "toMonth": 4,
            "toDay": 30,
            "tou_periods": {
                "OFF_PEAK": {"periods": [_w(0, 6, 5, 0)]},
                "SUPER_OFF_PEAK": {"periods": [_w(0, 6, 0, 5)]},
            },
        },
        "Winter": {
            "fromMonth": 5,
            "fromDay": 1,
            "toMonth": 9,
            "toDay": 30,
            "tou_periods": {
                "OFF_PEAK": {
                    "periods": [_w(0, 4, 5, 14), _w(0, 4, 20, 0), _w(5, 6, 5, 0)]
                },
                "ON_PEAK": {"periods": [_w(0, 4, 14, 20)]},
                "SUPER_OFF_PEAK": {"periods": [_w(0, 4, 0, 5), _w(5, 6, 0, 5)]},
            },
        },
    },
}


# DUKE with buy and sell prices; sell is half of buy
_CHARGES = {
    "ALL": {"rates": {"ALL": 0}},
    "Summer": {"rates": {"OFF_PEAK": 0.158036, "SUPER_OFF_PEAK": 0.146273}},
    "Winter": {
        "rates": {"OFF_PEAK": 0.158036, "ON_PEAK": 0.30, "SUPER_OFF_PEAK": 0.146273}
    },
}


DUKE_PRICED = dict(
    copy.deepcopy(DUKE),
    currency="USD",
    energy_charges=copy.deepcopy(_CHARGES),
    sell_tariff={
        "seasons": copy.deepcopy(DUKE["seasons"]),
        "energy_charges": {
            season: {"rates": {k: v / 2 for k, v in c["rates"].items()}}
            for season, c in _CHARGES.items()
        },
    },
)


# A one-day critical-peak season inside Winter, with its own rates
CPP_SEASON = {
    "fromMonth": 7,
    "fromDay": 16,
    "toMonth": 7,
    "toDay": 16,
    "tou_periods": {
        "ON_PEAK": {"periods": [{"toDayOfWeek": 6, "fromHour": 6, "toHour": 9}]},
        "OFF_PEAK": {"periods": [{"toDayOfWeek": 6, "fromHour": 9, "toHour": 6}]},
    },
}


CPP_RATES = {"rates": {"ON_PEAK": 0.90, "OFF_PEAK": 0.158036}}


def powerwall(api):
    # A TeslaPowerwall2 on the api's master, with the cloud cache expired
    master = api.master
    master.config["sources"] = {
        "Powerwall2": {"enabled": True, "serverIP": "1.2.3.4", "cloudID": "42"}
    }
    from TWCManager.EMS.TeslaPowerwall2 import TeslaPowerwall2

    pw = TeslaPowerwall2(master)
    pw.cloudCacheTime = 0
    return pw
