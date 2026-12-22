import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohomekit.controller.abstract import AbstractPairing
from aiohomekit.controller.ip.pairing import IpPairing
from aiohomekit.model import Accessory
from aiohomekit.model.characteristics import CharacteristicsTypes as C
from aiohomekit.model.services import ServicesTypes

from ctl.api import models
from ctl.home import thermostat


def _ecobee(**vendor: object):
    accessory = Accessory.create_with_info(1, "Ecobee", "ecobee", "x", "1", "1")
    service = accessory.add_service(ServicesTypes.THERMOSTAT)
    service.add_char(C.TEMPERATURE_CURRENT).set_value(21.5)
    service.add_char(C.HEATING_COOLING_TARGET).set_value(1)
    for name, value in vendor.items():
        service.add_char(getattr(C, f"VENDOR_ECOBEE_{name}")).set_value(value)
    return service


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_announcement_starts_no_second_reading_in_the_background(self) -> None:
        pairing_data = {
            "AccessoryPairingID": "AA:BB:CC:DD:EE:FF",
            "AccessoryLTPK": "00" * 32,
            "iOSPairingId": "me",
            "iOSDeviceLTSK": "00" * 32,
            "iOSDeviceLTPK": "00" * 32,
            "AccessoryIP": "192.0.2.1",
            "AccessoryPort": 1,
            "Connection": "IP",
        }
        announced = SimpleNamespace(config_num=3, state_num=1, name="Hall")
        for saved, readings in (({"pairing": pairing_data}, 0), (None, 1)):  # without it, the library reads
            pairing = IpPairing(SimpleNamespace(_char_cache=thermostat._remembered(saved)), pairing_data)
            with patch("aiohomekit.controller.abstract.async_create_task", side_effect=lambda c: c.close()) as task:
                AbstractPairing._async_description_update(pairing, announced)
            self.assertEqual(task.call_count, readings)


class EcobeeComfortTests(unittest.TestCase):
    def test_home_sleep_and_away_are_read_by_their_own_names(self) -> None:
        service = _ecobee(
            CURRENT_MODE=1,
            HOME_TARGET_HEAT=21.0,
            SLEEP_TARGET_HEAT=18.0,
            SLEEP_TARGET_COOL=26.0,
            SET_HOLD_SCHEDULE=0,
            CLEAR_HOLD=False,
            FAN_READ_SPEED=40.0,
        )
        reading = models.ThermostatStatus.model_validate(thermostat._describe(service, "Hall"))
        self.assertEqual(reading.comfort, "sleep")
        self.assertEqual([item.name for item in reading.comforts], ["home", "sleep"])
        self.assertEqual(reading.comforts[1].cool_to, 26.0)
        self.assertTrue(reading.can_choose_comfort and reading.can_resume)
        self.assertEqual(reading.fan_speed, 40)

    def test_other_thermostats_have_no_comfort_settings(self) -> None:
        reading = thermostat._describe(_ecobee(), "Hall")
        self.assertIsNone(reading["comfort"])
        self.assertEqual(reading["comforts"], [])
        self.assertFalse(reading["can_choose_comfort"])


if __name__ == "__main__":
    unittest.main()
