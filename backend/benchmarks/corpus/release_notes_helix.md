# Helix firmware release notes

## Version 3.2
Firmware 3.2 for the Helix C2 controller adds collision detection v2, which stops the arm within 80 milliseconds of an unexpected contact.
It also fixes false positives of error ERR-2207 that occurred after a cold start.

### Configuration
The maximum collaborative speed is set in `helix.toml`:

```toml
[safety]
max_speed_mm_s = 250
collision_detection = "v2"
```

## Version 3.1
Firmware 3.1 introduced the REST telemetry endpoint `/v1/telemetry` and raised the log retention to 30 days.

| Version | Release date | Highlight |
|---|---|---|
| 3.2 | 2026-02-10 | Collision detection v2 |
| 3.1 | 2025-11-03 | REST telemetry endpoint |
