from TWCManager.TWCMaster import TWCMaster
from unittest.mock import Mock

CONFIG = {
    "config": {
        "debugOutputToFile": False,
        "subtractChargerLoad": False,
        "treatGenerationAsGridDelivery": False,
        "wiringMaxAmpsAllTWCs": 80,
        "maxAmpsAllowedFromGrid": None,
        "settingsPath": None,
    }
}


def make(tmp_path):
    cfg = {"config": dict(CONFIG["config"], settingsPath=str(tmp_path))}
    m = TWCMaster("AB", cfg)
    api = Mock()
    api.fleetSlot = Mock(accessToken="", refreshToken="", expireTime=0, source="pasted")
    api.ownerSlot = Mock(accessToken="", refreshToken="", expireTime=0, source="pasted")
    m.getModuleByName = Mock(side_effect=lambda n: api if n == "TeslaAPI" else None)
    return m
