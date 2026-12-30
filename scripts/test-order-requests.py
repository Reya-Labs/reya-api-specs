"""Exercise shared REST/WS schemas against real request payloads."""
import json
from pathlib import Path
import unittest

from jsonschema import Draft7Validator


SCHEMA = json.loads((Path(__file__).resolve().parent.parent / "trading-schemas.json").read_text())


class OrderRequestsTest(unittest.TestCase):
    def validator(self, operation):
        return Draft7Validator({**SCHEMA, "$ref": f"#/definitions/{operation}OrderRequest"})

    def payload(self, operation, order_type="STOP_LOSS", tif="GTC"):
        result = dict(
            exchangeId=1, symbol="ETHRUSDPERP", accountId=123,
            isBuy=False, limitPx="2490", orderType=order_type, timeInForce=tif,
            signature="0x" + "11" * 65, nonce="1",
            signerWallet="0x" + "11" * 20, deadline=1900000000,
        )
        if operation == "Modify":
            result["orderId"] = "123"
        if order_type == "LIMIT":
            result.update(qty="1", postOnly=False)
            # A create that can rest takes no `reduceOnly`, false included; a
            # modify restates it for every LIMIT.
            if operation == "Modify" or tif == "IOC":
                result["reduceOnly"] = False
        elif order_type == "TWAP":
            result.update(qty="1", reduceOnly=False, twap=dict(durationSecs=7200, intervalSecs=60))
        else:
            result["triggerPx"] = "2500"
        if tif == "GTT":
            result["expiresAfter"] = 1900000600
        return result

    def test_trigger_flags_must_be_absent(self):
        for operation in ("Create", "Modify"):
            validator = self.validator(operation)
            for order_type in ("STOP_LOSS", "TAKE_PROFIT"):
                for tif in ("IOC", "GTC", "GTT"):
                    payload = self.payload(operation, order_type, tif)
                    with self.subTest(operation=operation, order_type=order_type, tif=tif):
                        validator.validate(payload)
                        for field in ("reduceOnly", "postOnly"):
                            for value in (False, True, None, 0, "false"):
                                self.assertFalse(validator.is_valid({**payload, field: value}))
                        self.assertFalse(validator.is_valid({**payload, "reduceOnly": False, "postOnly": False}))

    def test_a_trigger_order_needs_its_price_and_its_direction(self):
        validator = self.validator("Create")
        limit = self.payload("Create", "LIMIT")
        price, direction = {"triggerPx": "2500"}, {"triggerDirection": "ABOVE"}
        validator.validate({**limit, **price, **direction})
        validator.validate({**self.payload("Create", "LIMIT", "IOC"), **price, **direction})
        self.assertFalse(validator.is_valid({**limit, **price}))
        self.assertFalse(validator.is_valid({**limit, **direction}))
        self.assertFalse(validator.is_valid({**limit, **price, "triggerDirection": "UP"}))
        stop = self.payload("Create")
        self.assertFalse(validator.is_valid({**stop, **direction}))
        validator.validate({**stop, "qty": "0.5"})

    def test_attached_triggers(self):
        validator = self.validator("Create")
        leg = dict(
            orderType="STOP_LOSS", triggerPx="2400", limitPx="2328", timeInForce="IOC",
            nonce="2", signature="0x" + "11" * 65,
        )
        take = {**leg, "orderType": "TAKE_PROFIT", "triggerPx": "2600", "nonce": "3"}
        order = self.payload("Create", "LIMIT")
        for legs in ([leg], [take], [leg, take]):
            validator.validate({**order, "attachedTriggers": legs})
        validator.validate({**self.payload("Create"), "qty": "1", "attachedTriggers": [take]})
        for legs in ([], [leg, take, take], [{**leg, "orderType": "LIMIT"}]):
            self.assertFalse(validator.is_valid({**order, "attachedTriggers": legs}))
        for field in leg:
            partial = {key: value for key, value in leg.items() if key != field}
            self.assertFalse(validator.is_valid({**order, "attachedTriggers": [partial]}), field)

    def test_a_twap_needs_its_schedule_and_is_the_only_order_with_one(self):
        validator = self.validator("Create")
        order = self.payload("Create", "TWAP", "GTT")
        schedule = order["twap"]
        validator.validate(order)
        validator.validate({**order, "reduceOnly": True, "twap": {**schedule, "slippageBps": 300, "randomize": True}})
        for field in ("twap", "qty", "expiresAfter", "reduceOnly"):
            self.assertFalse(validator.is_valid({key: value for key, value in order.items() if key != field}), field)
        for changed in (
            {"durationSecs": 299}, {"durationSecs": 86401}, {"intervalSecs": 29}, {"intervalSecs": 3601},
            {"slippageBps": 0}, {"slippageBps": 301}, {"slippageBps": 0.5}, {"randomize": "yes"},
        ):
            self.assertFalse(validator.is_valid({**order, "twap": {**schedule, **changed}}), changed)
        for extra in ({"triggerPx": "2500"}, {"triggerDirection": "ABOVE"}, {"attachedTriggers": [None]}):
            self.assertFalse(validator.is_valid({**order, **extra}), extra)
        validator.validate({**order, "postOnly": False})
        for wrong in ({"timeInForce": "GTC"}, {"timeInForce": "IOC"}, {"postOnly": True}):
            self.assertFalse(validator.is_valid({**order, **wrong}), wrong)
        for operation in ("Create", "Modify"):
            for order_type in ("LIMIT", "STOP_LOSS"):
                other = self.payload(operation, order_type)
                self.validator(operation).validate(other)
                self.assertFalse(self.validator(operation).is_valid({**other, "twap": schedule}))
        self.assertFalse(self.validator("Modify").is_valid({**order, "orderId": "123", "postOnly": False}))

    def test_what_is_set_at_creation_is_refused_on_a_modify(self):
        validator = self.validator("Modify")
        leg = dict(
            orderType="STOP_LOSS", triggerPx="2400", limitPx="2328", timeInForce="IOC",
            nonce="2", signature="0x" + "11" * 65,
        )
        for order_type in ("LIMIT", "STOP_LOSS", "TAKE_PROFIT"):
            payload = self.payload("Modify", order_type)
            validator.validate(payload)
            for field, value in (("triggerDirection", "ABOVE"), ("attachedTriggers", [leg])):
                with self.subTest(order_type=order_type, field=field):
                    self.assertFalse(validator.is_valid({**payload, field: value}))

    def test_limit_modify_still_requires_both_booleans(self):
        validator = self.validator("Modify")
        payload = self.payload("Modify", "LIMIT")
        validator.validate(payload)
        for field in ("reduceOnly", "postOnly"):
            omitted = {key: value for key, value in payload.items() if key != field}
            self.assertFalse(validator.is_valid(omitted))
        validator.validate({**payload, "postOnly": True})

    def test_modify_variants_are_disjoint_and_preserve_common_requirements(self):
        Draft7Validator.check_schema(SCHEMA)
        variants = {
            name: Draft7Validator({**SCHEMA, "$ref": f"#/definitions/{name}"})
            for name in ("LimitModifyOrderRequest", "TriggerModifyOrderRequest")
        }
        validator = self.validator("Modify")
        for order_type in ("LIMIT", "STOP_LOSS", "TAKE_PROFIT"):
            payload = self.payload("Modify", order_type)
            expected = "LimitModifyOrderRequest" if order_type == "LIMIT" else "TriggerModifyOrderRequest"
            with self.subTest(order_type=order_type):
                self.assertEqual([name for name, v in variants.items() if v.is_valid(payload)], [expected])
                for field in ("exchangeId", "symbol", "accountId", "isBuy", "limitPx", "orderType", "timeInForce", "signature", "nonce", "signerWallet", "deadline"):
                    self.assertFalse(validator.is_valid({key: value for key, value in payload.items() if key != field}), field)
                no_target = {key: value for key, value in payload.items() if key != "orderId"}
                self.assertFalse(validator.is_valid(no_target))
                validator.validate({**no_target, "clientOrderId": "456"})
                # The existing API permits additional fields; the union must
                # not accidentally reject them while forbidding the flags.
                validator.validate({**payload, "futureField": "value"})
                self.assertFalse(validator.is_valid({**payload, "orderType": "UNKNOWN"}))


class TransportErrorsTest(unittest.TestCase):
    def test_transport_errors_and_removed_codes(self):
        validator = Draft7Validator({**SCHEMA, "$ref": "#/definitions/RequestError"})
        for code in ("SERVICE_UNAVAILABLE_ERROR", "ORDER_OUTCOME_UNKNOWN_ERROR", "INPUT_VALIDATION_ERROR"):
            with self.subTest(code=code):
                validator.validate({"error": code, "message": "Human text can change"})
        for code in ("NO_PRICES_FOUND_FOR_SYMBOL_ERROR", "UNAVAILABLE_MATCHING_ENGINE_ERROR", "UNAVAILABLE_ACCOUNT_OWNER_ERROR", "NOT_A_CODE"):
            with self.subTest(code=code):
                self.assertFalse(validator.is_valid({"error": code, "message": "Invalid"}))
        for field in ("nonce", "clientOrderId"):
            self.assertNotIn(field, SCHEMA["definitions"]["RequestError"]["properties"])


if __name__ == "__main__":
    unittest.main()
