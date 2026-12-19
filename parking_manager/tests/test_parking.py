import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from parking import ParkingError, ParkingLot, calculate_fee, normalize_plate  # noqa: E402

T0 = datetime(2026, 12, 7, 10, 0, 0)


@pytest.fixture
def lot(tmp_path):
    return ParkingLot(str(tmp_path / "parking.json"))


# ---- fees ----
@pytest.mark.parametrize("minutes,rate,expected", [
    (10, 20, (0, 0)),            # inside the 15 min grace period -> free
    (16, 20, (1, 20)),           # minimum one hour
    (130, 20, (3, 60)),          # 2h10m rounds up to 3 hours
    (600, 20, (10, 160)),        # capped at 8 hours of charge
    (24 * 60, 20, (24, 160)),    # one full day = one cap
    (25 * 60, 20, (25, 180)),    # a day plus one hour
])
def test_calculate_fee(minutes, rate, expected):
    assert calculate_fee(minutes, rate) == expected


# ---- plates ----
@pytest.mark.parametrize("raw,clean", [("mh 01-ab 1234", "MH01AB1234"), ("MH011234", "MH011234"),
                                       ("22BH1234AA", "22BH1234AA")])
def test_valid_plates(raw, clean):
    assert normalize_plate(raw) == clean


@pytest.mark.parametrize("raw", ["", "   ", "ABC", "1234", "MH01AB12", "@@@"])
def test_invalid_plates(raw):
    with pytest.raises(ParkingError):
        normalize_plate(raw)


# ---- entry / exit ----
def test_entry_assigns_slot_and_rejects_duplicate(lot):
    v = lot.enter("MH01AB1234", "Car", "Asha", now=T0)
    assert v["slot"] == "C1"
    with pytest.raises(ParkingError) as e:
        lot.enter("mh01ab1234", "Car", now=T0)
    assert e.value.status == 409


def test_bad_vehicle_type(lot):
    with pytest.raises(ParkingError):
        lot.enter("MH01AB1234", "Spaceship", now=T0)


def test_lot_full(lot):
    lot.update_settings(capacity={"Bike": 1})
    lot.enter("MH01AB0001", "Bike", now=T0)
    with pytest.raises(ParkingError) as e:
        lot.enter("MH01AB0002", "Bike", now=T0)
    assert "full" in e.value.message


def test_exit_creates_receipt_and_frees_slot(lot):
    lot.enter("MH01AB1234", "Car", now=T0)
    r = lot.exit("MH01AB1234", "UPI", now=T0 + timedelta(minutes=130))
    assert (r["hours"], r["fee"], r["payment"], r["id"]) == (3, 60, "UPI", 1)
    assert lot.list_parked() == []
    assert lot.enter("MH01AB9999", "Car", now=T0)["slot"] == "C1"   # slot reused


def test_exit_unknown_vehicle(lot):
    with pytest.raises(ParkingError) as e:
        lot.exit("MH01AB1234", now=T0)
    assert e.value.status == 404


def test_exit_bad_payment_method(lot):
    lot.enter("MH01AB1234", "Car", now=T0)
    with pytest.raises(ParkingError):
        lot.exit("MH01AB1234", "Bitcoin", now=T0)


def test_estimate_does_not_change_anything(lot):
    lot.enter("MH01AB1234", "Bike", now=T0)
    est = lot.estimate("MH01AB1234", now=T0 + timedelta(hours=2))
    assert est["fee"] == 20 and len(lot.list_parked()) == 1 and lot.receipts() == []


def test_cancel_entry_window(lot):
    lot.enter("MH01AB1234", "Car", now=T0)
    lot.cancel_entry("MH01AB1234", now=T0 + timedelta(minutes=2))
    assert lot.list_parked() == []
    lot.enter("MH01AB1234", "Car", now=T0)
    with pytest.raises(ParkingError):
        lot.cancel_entry("MH01AB1234", now=T0 + timedelta(minutes=30))


def test_search_parked(lot):
    lot.enter("MH01AB1234", "Car", "Asha Rao", now=T0)
    lot.enter("MH02CD5678", "Bike", "Ravi", now=T0)
    assert [v["plate"] for v in lot.list_parked("asharao", now=T0)] == ["MH01AB1234"]
    assert [v["plate"] for v in lot.list_parked("mh-02", now=T0)] == ["MH02CD5678"]


def test_overstay_flag(lot):
    lot.enter("MH01AB1234", "Car", now=T0)
    assert lot.get_vehicle("MH01AB1234", now=T0 + timedelta(hours=25))["overstay"] is True


# ---- passes ----
def test_pass_means_free_exit(lot):
    lot.add_pass("MH01AB1234", "Asha", 30, now=T0)
    lot.enter("MH01AB1234", "Car", now=T0)
    r = lot.exit("MH01AB1234", now=T0 + timedelta(hours=5))
    assert r["fee"] == 0 and r["pass_used"] is True


def test_expired_pass_is_not_free(lot):
    lot.add_pass("MH01AB1234", "Asha", 1, now=T0)
    lot.enter("MH01AB1234", "Car", now=T0 + timedelta(days=5))
    r = lot.exit("MH01AB1234", now=T0 + timedelta(days=5, hours=2))
    assert r["fee"] == 40 and r["pass_used"] is False


def test_pass_extends_and_removes(lot):
    lot.add_pass("MH01AB1234", days=10, now=T0)
    p = lot.add_pass("MH01AB1234", days=10, now=T0)
    assert p["valid_until"] == "2026-12-27"
    lot.remove_pass("MH01AB1234")
    with pytest.raises(ParkingError):
        lot.remove_pass("MH01AB1234")
    with pytest.raises(ParkingError):
        lot.add_pass("MH01AB1234", days=0)


# ---- receipts, csv, stats ----
def _two_receipts(lot):
    lot.enter("MH01AB1234", "Car", now=T0)
    lot.exit("MH01AB1234", now=T0 + timedelta(hours=2))
    lot.enter("MH02CD5678", "Bike", now=T0)
    lot.exit("MH02CD5678", now=T0 + timedelta(days=1, hours=2))


def test_receipt_filters(lot):
    _two_receipts(lot)
    assert len(lot.receipts()) == 2
    assert [r["plate"] for r in lot.receipts(vtype="Bike")] == ["MH02CD5678"]
    assert [r["plate"] for r in lot.receipts(date_from="2026-12-08")] == ["MH02CD5678"]
    assert [r["plate"] for r in lot.receipts(plate="mh-01")] == ["MH01AB1234"]
    assert lot.get_receipt(1)["plate"] == "MH01AB1234"
    with pytest.raises(ParkingError):
        lot.get_receipt(99)


def test_csv_export(lot):
    _two_receipts(lot)
    lines = lot.receipts_csv().strip().splitlines()
    assert lines[0].startswith("id,plate,type") and len(lines) == 3


def test_stats(lot):
    _two_receipts(lot)
    lot.enter("MH03EF0001", "Truck", now=T0 + timedelta(days=1, hours=3))
    s = lot.stats(now=T0 + timedelta(days=1, hours=3))
    assert s["parked"] == 1 and s["free"] == 23 and s["revenue_total"] == 40 + 100
    assert s["revenue_today"] == 100 and s["vehicles_today"] == 1
    assert s["last7"][-1]["revenue"] == 100 and len(s["last7"]) == 7


# ---- settings ----
def test_settings_validation(lot):
    with pytest.raises(ParkingError):
        lot.update_settings(rates={"Car": -5})
    with pytest.raises(ParkingError):
        lot.update_settings(rates={"Car": 12.5})
    with pytest.raises(ParkingError):
        lot.update_settings(rates={"Plane": 10})
    with pytest.raises(ParkingError):
        lot.update_settings(grace_minutes=500)
    assert lot.settings["rates"]["Car"] == 20          # unchanged after failures


def test_settings_change_affects_fee_and_cannot_shrink_below_used_slot(lot):
    lot.update_settings(rates={"Car": 30})
    lot.enter("MH01AB1234", "Car", now=T0)
    lot.enter("MH02AB1234", "Car", now=T0)             # slot C2
    with pytest.raises(ParkingError):
        lot.update_settings(capacity={"Car": 1})
    assert lot.exit("MH01AB1234", now=T0 + timedelta(hours=1))["fee"] == 30


# ---- persistence ----
def test_data_survives_restart(tmp_path):
    path = str(tmp_path / "p.json")
    a = ParkingLot(path)
    a.enter("MH01AB1234", "Car", "Asha", now=T0)
    a.add_pass("MH09ZZ9999", days=5, now=T0)
    a.update_settings(rates={"Car": 25})
    b = ParkingLot(path)
    assert b.list_parked(now=T0)[0]["plate"] == "MH01AB1234"
    assert b.settings["rates"]["Car"] == 25 and len(b.list_passes(now=T0)) == 1


def test_missing_or_corrupt_file_does_not_crash(tmp_path):
    path = tmp_path / "p.json"
    assert ParkingLot(str(path)).list_parked() == []          # missing file
    path.write_text("{ not json")
    assert ParkingLot(str(path)).list_parked() == []          # corrupt file
