# Queueless – Intelligent Queue Management System
CloudForge AI Hackathon '26 · AWS Student Builder Group UET Lahore

A backend that runs digital queues like a bank ticket machine: customers get a **unique token**,
counters **call the next customer**, and everyone gets a **live waiting-time estimate**.

**Stack:** Python, FastAPI, SQLite (data is saved in `queueless.db`).

## How to run
```bash
python -m venv .venv
# Windows:  .venv\Scripts\activate      Mac/Linux:  source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload
```
Open **http://127.0.0.1:8000/docs** – interactive Swagger page where you can try every API.

Run the tests: `pytest`

## How it works
- **Token:** `prefix + number`, e.g. `B-001`. A database UNIQUE rule makes duplicates impossible.
- **Order:** emergency (`priority: 1`) first, then oldest token first.
- **Waiting time:** `people ahead × average service minutes ÷ open counters`.
  The average uses real finished customers (after 3 of them), otherwise the queue's default guess.
- **Dynamic updates:** positions and waits are recalculated on every request, so cancelling a
  customer or closing a counter updates everyone automatically.
- **No double processing:** a token can only move waiting → serving → served/skipped
  (cancel allowed from waiting/serving). Any other move returns `409 Conflict`.
  Calling "next" is locked, so two counters can never grab the same customer.

## API testing examples (cURL)
```bash
# 1. Create a queue
curl -X POST localhost:8000/queues -H "Content-Type: application/json" \
  -d '{"name":"Bank Cashier","prefix":"B","default_service_minutes":5}'

# 2. Add two counters (queue id = 1)
curl -X POST localhost:8000/queues/1/counters -H "Content-Type: application/json" -d '{"name":"Counter 1"}'
curl -X POST localhost:8000/queues/1/counters -H "Content-Type: application/json" -d '{"name":"Counter 2"}'

# 3. Customers take tokens (priority 1 = emergency)
curl -X POST localhost:8000/queues/1/tokens -H "Content-Type: application/json" -d '{"customer_name":"Ali"}'
curl -X POST localhost:8000/queues/1/tokens -H "Content-Type: application/json" -d '{"customer_name":"Sara"}'
curl -X POST localhost:8000/queues/1/tokens -H "Content-Type: application/json" -d '{"customer_name":"Ahmed","priority":1}'

# 4. See the live queue
curl localhost:8000/queues/1/status

# 5. Counter 1 calls the next customer
curl -X POST localhost:8000/counters/1/call-next

# 6. Finish, skip, or cancel a token (token id = 3)
curl -X POST localhost:8000/tokens/3/serve
curl -X POST localhost:8000/tokens/2/cancel

# 7. Check one token (position + waiting time)
curl localhost:8000/tokens/2

# 8. Close a counter (waiting times go up)
curl -X PATCH localhost:8000/counters/2 -H "Content-Type: application/json" -d '{"status":"closed"}'
```

## All endpoints
| Method | Path | What it does |
|---|---|---|
| POST | `/queues` | Create a queue |
| GET | `/queues` | List queues |
| GET | `/queues/{id}/status` | Now serving + waiting list with waits |
| POST | `/queues/{id}/counters` | Add a counter |
| PATCH | `/counters/{id}` | Open/close a counter |
| POST | `/counters/{id}/call-next` | Counter calls next customer |
| POST | `/queues/{id}/tokens` | Customer takes a token |
| GET | `/tokens/{id}` | Token details, position, wait |
| POST | `/tokens/{id}/serve` `/skip` `/cancel` | Update customer state |

## Nice-to-haves done
Priority (emergency) queue · Swagger docs (auto at `/docs`) · Unit tests (`test_queueless.py`)

## Team
Team name: Great Minds
Members: Rafia Khan, Iqra Rubab
