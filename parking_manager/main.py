"""FastAPI backend for the Parking Manager.

Run:   fastapi dev main.py        (or: uvicorn main:app --reload)
Open:  http://127.0.0.1:8000/       -> web app
       http://127.0.0.1:8000/docs   -> interactive API docs
"""
import os
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from parking import ParkingError, ParkingLot

BASE = Path(__file__).resolve().parent
DATA_FILE = os.environ.get("PARKING_DATA", str(BASE / "data" / "parking.json"))
lot = ParkingLot(DATA_FILE)

app = FastAPI(title="Parking Manager API", version="1.0",
              description="Vehicle entry/exit, fees, slots, passes, receipts and reports.")


@app.exception_handler(ParkingError)
async def parking_error_handler(request, exc: ParkingError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


# ---------- request bodies ----------

class EntryIn(BaseModel):
    plate: str
    vehicle_type: str
    owner: str = ""


class ExitIn(BaseModel):
    payment: str = "Cash"


class PassIn(BaseModel):
    plate: str
    owner: str = ""
    days: int = 30


class SettingsIn(BaseModel):
    rates: Optional[dict[str, float]] = None
    capacity: Optional[dict[str, float]] = None
    grace_minutes: Optional[float] = None
    daily_cap_hours: Optional[float] = None


# ---------- web page ----------

@app.get("/", include_in_schema=False)
def home():
    return FileResponse(BASE / "static" / "index.html")


# ---------- dashboard ----------

@app.get("/api/stats", tags=["Dashboard"])
def stats():
    """Occupancy, revenue, averages and a 7-day revenue series."""
    return lot.stats()


@app.get("/api/slots", tags=["Dashboard"])
def slots():
    """Every slot and which plate (if any) is in it."""
    return lot.slots()


# ---------- vehicles ----------

@app.post("/api/vehicles/entry", status_code=201, tags=["Vehicles"])
def vehicle_entry(body: EntryIn):
    """Register a vehicle entering. Assigns the first free slot of its type."""
    return lot.enter(body.plate, body.vehicle_type, body.owner)


@app.get("/api/vehicles", tags=["Vehicles"])
def list_vehicles(search: str = ""):
    """Currently parked vehicles, with live duration and fee. Search by plate or owner."""
    return lot.list_parked(search)


@app.get("/api/vehicles/{plate}", tags=["Vehicles"])
def get_vehicle(plate: str):
    return lot.get_vehicle(plate)


@app.get("/api/vehicles/{plate}/estimate", tags=["Vehicles"])
def estimate(plate: str):
    """Fee if the vehicle left right now (nothing is saved)."""
    return lot.estimate(plate)


@app.post("/api/vehicles/{plate}/exit", tags=["Vehicles"])
def vehicle_exit(plate: str, body: ExitIn = ExitIn()):
    """Check a vehicle out, calculate the fee and create a receipt."""
    return lot.exit(plate, body.payment)


@app.delete("/api/vehicles/{plate}", status_code=204, tags=["Vehicles"])
def cancel_entry(plate: str):
    """Cancel a mistaken entry (only within a few minutes, no receipt)."""
    lot.cancel_entry(plate)
    return Response(status_code=204)


# ---------- receipts ----------

@app.get("/api/receipts", tags=["Receipts"])
def list_receipts(plate: str = "", vehicle_type: str = "",
                  date_from: str = Query("", description="YYYY-MM-DD"),
                  date_to: str = Query("", description="YYYY-MM-DD")):
    return lot.receipts(plate, vehicle_type, date_from, date_to)


@app.get("/api/receipts/export", tags=["Receipts"])
def export_receipts(plate: str = "", vehicle_type: str = "", date_from: str = "", date_to: str = ""):
    """Download the (filtered) receipts as a CSV file."""
    text = lot.receipts_csv(plate=plate, vtype=vehicle_type, date_from=date_from, date_to=date_to)
    return Response(text, media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="receipts.csv"'})


@app.get("/api/receipts/{receipt_id}", tags=["Receipts"])
def get_receipt(receipt_id: int):
    return lot.get_receipt(receipt_id)


# ---------- monthly passes ----------

@app.get("/api/passes", tags=["Passes"])
def list_passes():
    return lot.list_passes()


@app.post("/api/passes", status_code=201, tags=["Passes"])
def add_pass(body: PassIn):
    """Create or extend a monthly pass. Pass holders park free."""
    return lot.add_pass(body.plate, body.owner, body.days)


@app.delete("/api/passes/{plate}", status_code=204, tags=["Passes"])
def remove_pass(plate: str):
    lot.remove_pass(plate)
    return Response(status_code=204)


# ---------- settings ----------

@app.get("/api/settings", tags=["Settings"])
def get_settings():
    return lot.settings


@app.put("/api/settings", tags=["Settings"])
def update_settings(body: SettingsIn):
    """Change hourly rates, slot capacity, grace period or daily cap."""
    return lot.update_settings(body.rates, body.capacity, body.grace_minutes, body.daily_cap_hours)
