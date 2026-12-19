"""Core parking logic (no web framework in here).

Keeping the rules separate from FastAPI makes them easy to test and to explain
in the viva. Data is stored in a JSON file and written atomically.
"""
import copy
import csv
import io
import json
import math
import os
import re
import tempfile
import threading
from datetime import datetime, timedelta

DEFAULT_SETTINGS = {
    "rates": {"Bike": 10, "Car": 20, "Truck": 40},       # rupees per hour
    "capacity": {"Bike": 10, "Car": 10, "Truck": 4},     # number of slots
    "grace_minutes": 15,                                  # free if you leave within this
    "daily_cap_hours": 8,                                 # max charge per 24h = rate * this
}
PAYMENT_METHODS = ("Cash", "UPI", "Card")
CANCEL_WINDOW_MINUTES = 5       # mistaken entries can be cancelled within this time
OVERSTAY_MINUTES = 24 * 60      # flag vehicles parked longer than this

# Normal plates: MH01AB1234, MH011234.  Bharat series: 22BH1234AA.
PLATE_RE = re.compile(r"^([A-Z]{2}\d{1,2}[A-Z]{0,3}\d{4}|\d{2}BH\d{4}[A-Z]{1,2})$")


class ParkingError(Exception):
    """A predictable problem (bad input, lot full...). Carries an HTTP-style status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


# ---------- pure helper functions ----------

def normalize_plate(raw):
    plate = re.sub(r"[\s\-]", "", raw or "").upper()
    if not plate:
        raise ParkingError("Number plate cannot be empty.")
    if not PLATE_RE.match(plate):
        raise ParkingError(f"'{plate}' is not a valid number plate. Example: MH01AB1234.")
    return plate


def calculate_fee(minutes, rate, grace_minutes=15, daily_cap_hours=8):
    """Return (billable_hours, fee). Part hours round up, minimum 1 hour.

    Free inside the grace period. Each full 24h block is capped at
    rate * daily_cap_hours, and so is the remaining part-day.
    """
    if minutes <= grace_minutes:
        return 0, 0
    hours = max(1, math.ceil(minutes / 60))
    cap = rate * daily_cap_hours
    days, rem = divmod(hours, 24)
    return hours, days * cap + min(rem * rate, cap)


def _minutes_between(start_iso, end):
    return max(0, int((end - datetime.fromisoformat(start_iso)).total_seconds() // 60))


def _now_or(now):
    return (now or datetime.now()).replace(microsecond=0)


def _int_in_range(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value:
        raise ParkingError(f"{name} must be a whole number.")
    value = int(value)
    if not low <= value <= high:
        raise ParkingError(f"{name} must be between {low} and {high}.")
    return value


# ---------- the parking lot ----------

class ParkingLot:
    def __init__(self, path="data/parking.json"):
        self.path = path
        self._lock = threading.RLock()
        self.db = self._load()

    # --- storage ---
    def _fresh(self):
        return {"settings": copy.deepcopy(DEFAULT_SETTINGS), "parked": {}, "receipts": [],
                "passes": {}, "next_receipt_id": 1}

    def _load(self):
        db = self._fresh()
        try:
            with open(self.path, encoding="utf-8") as f:
                stored = json.load(f)
            if not isinstance(stored, dict):
                raise ValueError("bad file")
            stored_settings = stored.pop("settings", {})
            db.update(stored)
            db["settings"].update({k: v for k, v in stored_settings.items() if k in DEFAULT_SETTINGS})
        except (FileNotFoundError, ValueError):   # JSONDecodeError is a ValueError
            pass                                   # start with an empty lot
        return db

    def _save(self):
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.db, f, indent=2)
        os.replace(tmp, self.path)                 # atomic: never a half-written file

    @property
    def settings(self):
        return self.db["settings"]

    # --- slots ---
    @staticmethod
    def _prefix(vtype):
        return vtype[0].upper()

    def slots(self):
        taken = {v["slot"]: p for p, v in self.db["parked"].items()}
        out = []
        for vtype, count in self.settings["capacity"].items():
            for n in range(1, count + 1):
                slot = f"{self._prefix(vtype)}{n}"
                out.append({"slot": slot, "type": vtype, "plate": taken.get(slot)})
        return out

    def _free_slot(self, vtype):
        taken = {v["slot"] for v in self.db["parked"].values()}
        for n in range(1, self.settings["capacity"][vtype] + 1):
            slot = f"{self._prefix(vtype)}{n}"
            if slot not in taken:
                return slot
        return None

    # --- passes ---
    def _pass_active(self, plate, now):
        p = self.db["passes"].get(plate)
        return bool(p) and now.date().isoformat() <= p["valid_until"]

    def add_pass(self, plate, owner="", days=30, now=None):
        now = _now_or(now)
        plate = normalize_plate(plate)
        days = _int_in_range(days, "Pass days", 1, 365)
        existing = self.db["passes"].get(plate)
        start = now.date()
        if existing and existing["valid_until"] >= start.isoformat():
            start = datetime.fromisoformat(existing["valid_until"]).date()   # extend
        with self._lock:
            self.db["passes"][plate] = {"owner": (owner or "").strip()[:50],
                                        "valid_until": (start + timedelta(days=days)).isoformat()}
            self._save()
        return self.pass_info(plate, now)

    def pass_info(self, plate, now=None):
        now = _now_or(now)
        p = self.db["passes"][plate]
        return {"plate": plate, **p, "active": self._pass_active(plate, now)}

    def list_passes(self, now=None):
        now = _now_or(now)
        return [self.pass_info(p, now) for p in sorted(self.db["passes"])]

    def remove_pass(self, plate):
        plate = normalize_plate(plate)
        with self._lock:
            if plate not in self.db["passes"]:
                raise ParkingError("No pass found for that vehicle.", 404)
            del self.db["passes"][plate]
            self._save()

    # --- vehicles ---
    def enter(self, plate, vtype, owner="", now=None):
        now = _now_or(now)
        plate = normalize_plate(plate)
        if vtype not in self.settings["rates"]:
            raise ParkingError(f"Vehicle type must be one of: {', '.join(self.settings['rates'])}.")
        with self._lock:
            if plate in self.db["parked"]:
                raise ParkingError(f"{plate} is already parked.", 409)
            slot = self._free_slot(vtype)
            if slot is None:
                raise ParkingError(f"No free slots for {vtype}. The lot is full.", 409)
            self.db["parked"][plate] = {"type": vtype, "owner": (owner or "").strip()[:50],
                                        "entry": now.isoformat(), "slot": slot}
            self._save()
        return self._vehicle_view(plate, now)

    def _get_parked(self, plate):
        plate = normalize_plate(plate)
        if plate not in self.db["parked"]:
            raise ParkingError(f"{plate} is not parked here.", 404)
        return plate, self.db["parked"][plate]

    def _bill(self, plate, vehicle, now):
        s = self.settings
        minutes = _minutes_between(vehicle["entry"], now)
        rate = s["rates"][vehicle["type"]]
        pass_used = self._pass_active(plate, now)
        hours, fee = calculate_fee(minutes, rate, s["grace_minutes"], s["daily_cap_hours"])
        if pass_used:
            fee = 0
        return {"minutes": minutes, "hours": hours, "rate": rate, "fee": fee, "pass_used": pass_used}

    def _vehicle_view(self, plate, now):
        v = self.db["parked"][plate]
        bill = self._bill(plate, v, now)
        return {"plate": plate, **v, **bill, "overstay": bill["minutes"] > OVERSTAY_MINUTES}

    def get_vehicle(self, plate, now=None):
        plate, _ = self._get_parked(plate)
        return self._vehicle_view(plate, _now_or(now))

    def estimate(self, plate, now=None):
        return self.get_vehicle(plate, now)

    def list_parked(self, search="", now=None):
        now = _now_or(now)
        term = re.sub(r"[\s\-]", "", search or "").upper()
        rows = [self._vehicle_view(p, now) for p in self.db["parked"]
                if term in p or term in self.db["parked"][p]["owner"].upper().replace(" ", "")]
        return sorted(rows, key=lambda r: r["entry"])

    def exit(self, plate, payment="Cash", now=None):
        now = _now_or(now)
        if payment not in PAYMENT_METHODS:
            raise ParkingError(f"Payment method must be one of: {', '.join(PAYMENT_METHODS)}.")
        with self._lock:
            plate, v = self._get_parked(plate)
            bill = self._bill(plate, v, now)
            receipt = {"id": self.db["next_receipt_id"], "plate": plate, "type": v["type"],
                       "owner": v["owner"], "slot": v["slot"], "entry": v["entry"],
                       "exit": now.isoformat(), **bill, "payment": payment}
            self.db["next_receipt_id"] += 1
            self.db["receipts"].append(receipt)
            del self.db["parked"][plate]
            self._save()
        return receipt

    def cancel_entry(self, plate, now=None):
        """Undo a mistaken entry (no receipt). Only allowed shortly after entry."""
        now = _now_or(now)
        with self._lock:
            plate, v = self._get_parked(plate)
            if _minutes_between(v["entry"], now) > CANCEL_WINDOW_MINUTES:
                raise ParkingError(f"Entries can only be cancelled within {CANCEL_WINDOW_MINUTES} "
                                   "minutes. Use check-out instead.", 409)
            del self.db["parked"][plate]
            self._save()

    # --- receipts ---
    def receipts(self, plate="", vtype="", date_from="", date_to=""):
        term = re.sub(r"[\s\-]", "", plate or "").upper()
        out = []
        for r in self.db["receipts"]:
            day = r["exit"][:10]
            if term and term not in r["plate"]:
                continue
            if vtype and r["type"] != vtype:
                continue
            if date_from and day < date_from:
                continue
            if date_to and day > date_to:
                continue
            out.append(r)
        return sorted(out, key=lambda r: r["id"], reverse=True)

    def get_receipt(self, receipt_id):
        for r in self.db["receipts"]:
            if r["id"] == receipt_id:
                return r
        raise ParkingError("Receipt not found.", 404)

    def receipts_csv(self, **filters):
        cols = ["id", "plate", "type", "owner", "slot", "entry", "exit", "minutes", "hours",
                "rate", "fee", "pass_used", "payment"]
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(self.receipts(**filters))
        return buf.getvalue()

    # --- dashboard ---
    def stats(self, now=None):
        now = _now_or(now)
        today = now.date().isoformat()
        cap = self.settings["capacity"]
        parked_by_type = {t: 0 for t in cap}
        for v in self.db["parked"].values():
            parked_by_type[v["type"]] += 1
        recs = self.db["receipts"]
        today_recs = [r for r in recs if r["exit"][:10] == today]
        revenue_by_type = {t: 0 for t in cap}
        for r in recs:
            revenue_by_type[r["type"]] = revenue_by_type.get(r["type"], 0) + r["fee"]
        last7 = []
        for i in range(6, -1, -1):
            d = (now.date() - timedelta(days=i)).isoformat()
            last7.append({"date": d, "revenue": sum(r["fee"] for r in recs if r["exit"][:10] == d)})
        total_slots = sum(cap.values())
        return {
            "total_slots": total_slots,
            "parked": len(self.db["parked"]),
            "free": total_slots - len(self.db["parked"]),
            "occupancy": {t: {"parked": parked_by_type[t], "capacity": cap[t]} for t in cap},
            "revenue_today": sum(r["fee"] for r in today_recs),
            "revenue_total": sum(r["fee"] for r in recs),
            "vehicles_today": len(today_recs),
            "avg_minutes": round(sum(r["minutes"] for r in recs) / len(recs)) if recs else 0,
            "revenue_by_type": revenue_by_type,
            "last7": last7,
            "overstay_count": sum(1 for p in self.db["parked"]
                                  if self._vehicle_view(p, now)["overstay"]),
            "active_passes": sum(1 for p in self.db["passes"] if self._pass_active(p, now)),
        }

    # --- settings ---
    def update_settings(self, rates=None, capacity=None, grace_minutes=None, daily_cap_hours=None):
        new = copy.deepcopy(self.settings)
        types = list(new["rates"])
        for name, incoming, low, high, unit in (("rates", rates, 1, 10000, "Rate"),
                                                ("capacity", capacity, 0, 500, "Capacity")):
            for t, value in (incoming or {}).items():
                if t not in types:
                    raise ParkingError(f"Unknown vehicle type '{t}'.")
                new[name][t] = _int_in_range(value, f"{unit} for {t}", low, high)
        if grace_minutes is not None:
            new["grace_minutes"] = _int_in_range(grace_minutes, "Grace period", 0, 120)
        if daily_cap_hours is not None:
            new["daily_cap_hours"] = _int_in_range(daily_cap_hours, "Daily cap hours", 1, 24)
        with self._lock:
            for t in types:   # never shrink below a slot that is occupied
                used = [int(v["slot"][1:]) for v in self.db["parked"].values() if v["type"] == t]
                if used and new["capacity"][t] < max(used):
                    raise ParkingError(f"Cannot reduce {t} capacity below {max(used)}: "
                                       "a vehicle is parked in that slot.", 409)
            self.db["settings"] = new
            self._save()
        return new
