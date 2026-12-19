# Parking Manager

A parking lot management system. FastAPI (Python) backend, plain HTML/CSS/JS front end, JSON file storage.

**Framework:** FastAPI  |  **Python:** 3.10+  |  **Data:** `data/parking.json` (created automatically)

## Features
1. **Vehicle entry** with number-plate validation and automatic slot assignment (Bike / Car / Truck)
2. **Vehicle exit and billing**: part hours round up, free grace period, daily cap, payment method (Cash/UPI/Card)
3. **Fee check** before checkout (nothing is saved)
4. **Live slot map** and dashboard: occupancy, revenue today/total, average stay, 7-day revenue chart
5. **Parked vehicles** list with search by plate or owner, live fee, and an over-24h warning
6. **Receipts** with filters (plate, type, date range), printable receipt, **CSV export**
7. **Monthly passes**: pass holders park free; passes can be extended or removed
8. **Cancel a mistaken entry** (within 5 minutes)
9. **Settings**: change hourly rates, slots per type, grace period and daily cap
10. **Validation and errors**: bad plate, duplicate vehicle, lot full, unknown vehicle, invalid settings; corrupt or missing data file never crashes the app
11. Automatic API documentation at `/docs`

## Install and run
```
python -m venv .venv
.venv\Scripts\activate            # Windows   (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
fastapi dev main.py
```
Open http://127.0.0.1:8000/ for the app and http://127.0.0.1:8000/docs for the API.
(Alternative: `uvicorn main:app --reload`.) Development server: local use only.

## Fee rules
- Free if the vehicle leaves within the grace period (default 15 min).
- Otherwise hours = minutes / 60, rounded up, minimum 1 hour, times the hourly rate.
- Each 24 hours is capped at rate x daily-cap hours (default 8).
- Active monthly pass = Rs 0.
Example: Car (Rs 20/hr), 2h 10m -> 3 billable hours -> Rs 60.

## Project layout
```
main.py            FastAPI routes (thin layer)
parking.py         All business rules and JSON storage (no framework)
static/index.html  Front end (calls the /api endpoints)
data/              parking.json is created here
tests/             pytest tests
```

## API summary
| Method | Path | Purpose |
|---|---|---|
| GET | /api/stats, /api/slots | Dashboard data |
| POST | /api/vehicles/entry | Register entry |
| GET | /api/vehicles?search= | Parked vehicles |
| GET | /api/vehicles/{plate}/estimate | Fee right now |
| POST | /api/vehicles/{plate}/exit | Check out, create receipt |
| DELETE | /api/vehicles/{plate} | Cancel mistaken entry |
| GET | /api/receipts, /api/receipts/{id}, /api/receipts/export | Receipts and CSV |
| GET/POST/DELETE | /api/passes | Monthly passes |
| GET/PUT | /api/settings | Rates and capacity |

## Tests
```
python -m pytest -v
```
`tests/test_parking.py` covers fees, plates, entry/exit, passes, receipts, stats, settings and persistence.
`tests/test_api.py` tests the HTTP endpoints (needs the packages from requirements.txt).

## Notes
Uses fictional sample data only. Sample plate format: MH01AB1234.
