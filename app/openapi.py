START_EXAMPLE = {
    "session_id": "swagger-demo",
    "seq": 1,
    "type": "SESSION_START",
    "ts": "2026-12-10T22:00:00+06:00",
    "received_at": "2026-12-10T22:00:00+06:00",
    "config": {
        "night_start": "2026-12-10T22:00:00+06:00",
        "night_end": "2026-12-11T04:00:00+06:00",
        "hold_capacity_per_hour": 2,
        "gap_timeout_ms": 1500,
        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100}],
        "rules": {
            "version": "R-1",
            "default": {"decision": "APPROVE", "reason": "NONE"},
            "rules": [],
        },
    },
}

TRANSFER_EXAMPLE = {
    "session_id": "swagger-demo",
    "seq": 2,
    "type": "TRANSFER",
    "ts": "2026-12-10T22:01:00+06:00",
    "received_at": "2026-12-10T22:01:00+06:00",
    "account_id": "A-1",
    "amount": 70,
    "customer": {
        "id": "C-1",
        "segment": "SALARIED",
        "age_band": "26-35",
        "account_age_days": 300,
        "last_active_days": 0,
        "avg_monthly_out": 1000,
        "home_geo": "Dhaka",
    },
    "rail": "NPSB",
    "device_id": "D-1",
    "geo": "Dhaka",
    "counterparty": {
        "account_id": "X-1",
        "bank": "Another Bank",
        "name": "Demo Payee",
        "first_seen": "2026-11-20",
    },
}

DECIDE_REQUEST_BODY = {
    "required": True,
    "content": {
        "application/json": {
            "schema": {"type": "object"},
            "examples": {
                "start": {
                    "summary": "1. Start a night with ৳100",
                    "value": START_EXAMPLE,
                },
                "approve": {
                    "summary": "2. Send ৳70",
                    "value": TRANSFER_EXAMPLE,
                },
                "decline": {
                    "summary": "3. Try to send ৳50",
                    "value": {
                        **TRANSFER_EXAMPLE,
                        "seq": 3,
                        "amount": 50,
                        "ts": "2026-12-10T22:02:00+06:00",
                        "received_at": "2026-12-10T22:02:00+06:00",
                    },
                },
            },
        },
    },
}
