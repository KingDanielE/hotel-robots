# VC-200 lift controllers — Hotel Atlantic

This package runs **Elevator 1** and **Elevator 2** and exposes each one through
its address map, the way you would reach the real controller over a serial
cable. Everything you need to talk to it is below.

What the controllers *do* — timings, sequencing, side effects — is not in this
README and is not in the brief. Working that out is part of the exercise.

## Run it

Python 3.9+, no dependencies:

```bash
python3 server.py                 # http://127.0.0.1:8420
python3 server.py --port 9000     # somewhere else
```

Or with Docker:

```bash
docker build -t atlantic-lift .
docker run --rm -p 8420:8420 atlantic-lift
```

Check it is alive:

```bash
curl -s localhost:8420/health
# {"ok": true, "lifts": ["1", "2"], "uptime_s": 3.2}
```

Leave it running while you work. It keeps no state on disk — restart it and the
building starts over.

## Talking to a controller

Two lifts, `1` and `2`. Separate controllers, no connection between them.
Addresses may be decimal or `0x`-prefixed.

**Read a register**

```bash
curl -s localhost:8420/lift/1/register/0x00
# {"address": 0, "value": 3}
```

**Read a coil**

```bash
curl -s localhost:8420/lift/1/coil/0x13
# {"address": 19, "value": 1}
```

**Write a coil**

```bash
curl -s -X POST localhost:8420/lift/1/coil/0x13 -d '{"value": 1}'
# 202, empty body
```

A write returns `202` and an empty body. That is not a confirmation that
anything happened — it only means the request reached the controller.

Unknown addresses return `404` with a message. Malformed writes return `400`.

## The maintenance channel

Separate from the controller interface, and not something the bus can do. In a
real building an engineer with a key does this. Wire it to your fault controls
so you can reach the failure paths on demand.

```bash
# take a lift out of service for 90 seconds
curl -s -X POST localhost:8420/maintenance/1/out_of_service -d '{"seconds": 90}'

# put it back now
curl -s -X POST localhost:8420/maintenance/1/restore

# push a guest into the building: someone on floor 4 wanting floor 0
curl -s -X POST localhost:8420/maintenance/1/summon_guest -d '{"at_floor": 4, "to_floor": 0}'
```

Guests come and go on their own as well. You do not have to summon them; the
control is there so you can create the situation you want to test.
