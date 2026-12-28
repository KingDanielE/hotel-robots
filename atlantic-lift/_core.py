"""VertiCore VC-200 simulator.

Implements spec sheet A: coils and registers over a slow polled bus, a 250 ms
scan cycle, unacknowledged writes, momentary call coils, a robot-mode grant
delay, a heartbeat watchdog, and guest traffic that competes for the car.

Nothing here knows about the orchestrator. The only way in is read_register /
read_coil / write_coil on one of the two ports.
"""

import random

import hotel

# --- registers (read-only, 16-bit) ---
REG_CURRENT_FLOOR = 0x00
REG_MOTION = 0x01
REG_DOOR_STATE = 0x02
REG_MODE_STATE = 0x03
REG_STATUS_FLAGS = 0x04
REG_CAR_POSITION_CM = 0x05

# --- coils (1-bit) ---
COIL_AT_DOOR_ZONE = 0x08
COIL_HALL_CALL_BASE = 0x10   # 0x10 + floor
COIL_CAR_CALL_BASE = 0x18    # 0x18 + floor
COIL_CONTROL_ENABLE = 0x20
COIL_REQUEST_MODE = 0x21
COIL_RELEASE_MODE = 0x22
COIL_DOOR_HOLD = 0x23
COIL_HEARTBEAT = 0x24

MOTION_IDLE, MOTION_UP, MOTION_DOWN = 0, 1, 2
DOOR_CLOSED, DOOR_OPENING, DOOR_OPEN, DOOR_CLOSING = 0, 1, 2, 3
MODE_PASSENGER, MODE_GRANT_PENDING, MODE_ROBOT = 0, 1, 2

FLAG_DOOR_OBSTRUCTED = 1 << 0
FLAG_OVERLOAD = 1 << 1
FLAG_INSPECTION = 1 << 2
FLAG_OUT_OF_SERVICE = 1 << 3

SCAN_PERIOD = 0.25
FLOOR_HEIGHT_CM = 300
CAR_SPEED_CM_S = 120.0
DOOR_TRANSIT = 1.5
DOOR_OPEN_DWELL = 25.0
DOOR_HOLD_EXTENSION = 10.0
GRANT_DELAY = 5.0
HEARTBEAT_TIMEOUT = 120.0
WRITE_DROP_RATE = 0.08  # the bus loses writes; this is why you read back


class PortError(RuntimeError):
    pass


class _Port:
    def __init__(self, controller, writable):
        self._c = controller
        self._writable = writable

    def read_register(self, addr):
        return self._c._read_register(addr)

    def read_coil(self, addr):
        return self._c._read_coil(addr)

    def write_coil(self, addr, value):
        if not self._writable:
            raise PortError("port A is a monitor port; it accepts reads only")
        self._c._queue_write(addr, value)


class VertiCore:
    def __init__(self, seed=7, log=None):
        self.rng = random.Random(seed)
        self.log = log
        self.now = 0.0

        self.position_cm = float(hotel.GROUND_FLOOR * FLOOR_HEIGHT_CM)
        self.motion = MOTION_IDLE
        self.door_state = DOOR_CLOSED
        self.mode_state = MODE_PASSENGER
        self.status_flags = 0

        self.hall_calls = set()
        self.car_calls = set()
        self.deferred_hall_calls = set()  # guests waiting while robot mode holds the car
        self.control_enabled = False

        self._door_timer = 0.0
        self._door_deadline = 0.0
        self._target = None
        self._mode_requested_at = None
        self._last_heartbeat = None
        self._pending_writes = []
        self._scan_due = 0.0
        self._image = {}

        self.occupants = 0            # guests in the car
        self._guest_destinations = {}
        self._next_guest_at = 40.0
        self._oos_until = None

        self.riders = []              # robots physically inside the car
        self._refresh_image()

    # ---- public wiring -------------------------------------------------
    @property
    def port_a(self):
        return _Port(self, writable=False)

    @property
    def port_b(self):
        return _Port(self, writable=True)

    @property
    def current_floor(self):
        return int(round(self.position_cm / FLOOR_HEIGHT_CM))

    @property
    def at_door_zone(self):
        return abs(self.position_cm - self.current_floor * FLOOR_HEIGHT_CM) < 1.0

    def inject_out_of_service(self, duration):
        self.status_flags |= FLAG_OUT_OF_SERVICE
        self._oos_until = self.now + duration
        self.motion = MOTION_IDLE
        self._target = None
        if self.log:
            self.log("ELEV", f"out of service for {duration:.0f}s (maintenance recall)")

    def summon_guest(self, at_floor=None, to_floor=None):
        at_floor = self.rng.choice(list(hotel.FLOORS)) if at_floor is None else at_floor
        to_floor = to_floor if to_floor is not None else self._other_floor(at_floor)
        self._guest_destinations.setdefault(at_floor, []).append(to_floor)
        self._register_hall_call(at_floor)
        if self.log:
            self.log("ELEV", f"guest at floor {at_floor} wants floor {to_floor}")

    # ---- simulation ----------------------------------------------------
    def tick(self, dt):
        self.now += dt
        self._tick_service_state()
        self._tick_guests()
        if self.now >= self._scan_due:
            self._scan_due = self.now + SCAN_PERIOD
            self._apply_pending_writes()
            self._tick_mode()
            self._refresh_image()
        if not self._out_of_service():
            self._tick_motion(dt)
            self._tick_doors(dt)

    def _out_of_service(self):
        return bool(self.status_flags & (FLAG_OUT_OF_SERVICE | FLAG_INSPECTION))

    def _tick_service_state(self):
        if self._oos_until is not None and self.now >= self._oos_until:
            self.status_flags &= ~FLAG_OUT_OF_SERVICE
            self._oos_until = None
            if self.log:
                self.log("ELEV", "back in service")

    def _other_floor(self, floor):
        choices = [f for f in hotel.FLOORS if f != floor]
        return self.rng.choice(choices)

    def _tick_guests(self):
        if self.now < self._next_guest_at:
            return
        self._next_guest_at = self.now + self.rng.uniform(45, 110)
        self.summon_guest()

    def _register_hall_call(self, floor):
        if self.mode_state == MODE_ROBOT:
            self.deferred_hall_calls.add(floor)
        else:
            self.hall_calls.add(floor)

    def _tick_mode(self):
        if self.mode_state == MODE_GRANT_PENDING:
            ready = (
                self.motion == MOTION_IDLE
                and self.door_state == DOOR_CLOSED
                and self.occupants == 0
                and not self._out_of_service()
                and self.now - self._mode_requested_at >= GRANT_DELAY
            )
            if ready:
                self.mode_state = MODE_ROBOT
                self._last_heartbeat = self.now
                self.deferred_hall_calls |= self.hall_calls
                self.hall_calls.clear()
                if self.log:
                    self.log("ELEV", "robot mode granted")
        elif self.mode_state == MODE_ROBOT:
            if self.now - self._last_heartbeat > HEARTBEAT_TIMEOUT:
                if self.log:
                    self.log("ELEV", "heartbeat lost — releasing car to passengers")
                self._leave_robot_mode()

    def _leave_robot_mode(self):
        self.mode_state = MODE_PASSENGER
        self.car_calls.clear()
        self._mode_requested_at = None
        self._last_heartbeat = None
        self.hall_calls |= self.deferred_hall_calls
        self.deferred_hall_calls.clear()

    def _tick_motion(self, dt):
        if self.door_state != DOOR_CLOSED:
            self.motion = MOTION_IDLE
            return
        if self._target is None:
            self._target = self._choose_target()
            if self._target is None:
                self.motion = MOTION_IDLE
                return
        target_cm = self._target * FLOOR_HEIGHT_CM
        delta = target_cm - self.position_cm
        if abs(delta) <= CAR_SPEED_CM_S * dt:
            self.position_cm = float(target_cm)
            self.motion = MOTION_IDLE
            floor = self._target
            self._target = None
            self._serve_floor(floor)
        else:
            step = CAR_SPEED_CM_S * dt
            self.position_cm += step if delta > 0 else -step
            self.motion = MOTION_UP if delta > 0 else MOTION_DOWN
            for robot in self.riders:
                robot.carry_to_floor(self.current_floor)

    def _choose_target(self):
        pending = set(self.car_calls)
        if self.mode_state != MODE_ROBOT:
            pending |= self.hall_calls
        if not pending:
            return None
        here = self.position_cm / FLOOR_HEIGHT_CM
        return min(pending, key=lambda f: abs(f - here))

    def _serve_floor(self, floor):
        self.hall_calls.discard(floor)
        self.car_calls.discard(floor)
        for robot in self.riders:
            robot.carry_to_floor(floor)
        self._open_doors()
        if self.mode_state != MODE_ROBOT:
            # guests get out here, and anyone waiting here gets in
            self.occupants = max(0, self.occupants - 1) if self.occupants else 0
            for dest in self._guest_destinations.pop(floor, []):
                self.occupants += 1
                self.car_calls.add(dest)

    def _open_doors(self):
        self.door_state = DOOR_OPENING
        self._door_timer = DOOR_TRANSIT

    def _tick_doors(self, dt):
        if self.door_state == DOOR_OPENING:
            self._door_timer -= dt
            if self._door_timer <= 0:
                self.door_state = DOOR_OPEN
                self._door_deadline = self.now + DOOR_OPEN_DWELL
        elif self.door_state == DOOR_OPEN:
            if self.now >= self._door_deadline:
                self.door_state = DOOR_CLOSING
                self._door_timer = DOOR_TRANSIT
        elif self.door_state == DOOR_CLOSING:
            self._door_timer -= dt
            if self._door_timer <= 0:
                self.door_state = DOOR_CLOSED
                self.status_flags &= ~FLAG_DOOR_OBSTRUCTED

    # ---- bus -----------------------------------------------------------
    def _queue_write(self, addr, value):
        self._pending_writes.append((addr, int(value)))

    def _apply_pending_writes(self):
        writes, self._pending_writes = self._pending_writes, []
        for addr, value in writes:
            if self.rng.random() < WRITE_DROP_RATE:
                continue  # silently lost on the bus
            self._apply_write(addr, value)

    def _apply_write(self, addr, value):
        if addr == COIL_CONTROL_ENABLE:
            self.control_enabled = bool(value)
            return
        if not self.control_enabled or not value:
            return
        if addr == COIL_REQUEST_MODE:
            if self.mode_state == MODE_PASSENGER and not self._out_of_service():
                self.mode_state = MODE_GRANT_PENDING
                self._mode_requested_at = self.now
        elif addr == COIL_RELEASE_MODE:
            if self.mode_state in (MODE_GRANT_PENDING, MODE_ROBOT):
                self._leave_robot_mode()
        elif addr == COIL_HEARTBEAT:
            if self.mode_state == MODE_ROBOT:
                self._last_heartbeat = self.now
        elif addr == COIL_DOOR_HOLD:
            if self.door_state in (DOOR_OPENING, DOOR_OPEN):
                self._door_deadline = max(self._door_deadline, self.now + DOOR_HOLD_EXTENSION)
        elif COIL_HALL_CALL_BASE <= addr < COIL_HALL_CALL_BASE + 8:
            if self._out_of_service():
                return
            floor = addr - COIL_HALL_CALL_BASE
            if floor in hotel.FLOORS:
                if self.mode_state == MODE_ROBOT:
                    self.car_calls.add(floor)  # in robot mode the landing button acts as a car call
                else:
                    self.hall_calls.add(floor)
        elif COIL_CAR_CALL_BASE <= addr < COIL_CAR_CALL_BASE + 8:
            if self._out_of_service():
                return
            floor = addr - COIL_CAR_CALL_BASE
            if floor in hotel.FLOORS and self.mode_state == MODE_ROBOT:
                self.car_calls.add(floor)
            # outside robot mode this write is silently ignored

    def _refresh_image(self):
        image = {
            REG_CURRENT_FLOOR: self.current_floor,
            REG_MOTION: self.motion,
            REG_DOOR_STATE: self.door_state,
            REG_MODE_STATE: self.mode_state,
            REG_STATUS_FLAGS: self.status_flags,
            REG_CAR_POSITION_CM: int(self.position_cm),
            COIL_AT_DOOR_ZONE: int(self.at_door_zone),
            COIL_CONTROL_ENABLE: int(self.control_enabled),
        }
        for floor in hotel.FLOORS:
            image[COIL_HALL_CALL_BASE + floor] = int(floor in self.hall_calls)
            image[COIL_CAR_CALL_BASE + floor] = int(floor in self.car_calls)
        self._image = image

    def _read_register(self, addr):
        if addr not in (REG_CURRENT_FLOOR, REG_MOTION, REG_DOOR_STATE,
                        REG_MODE_STATE, REG_STATUS_FLAGS, REG_CAR_POSITION_CM):
            raise PortError(f"no register at {addr:#04x}")
        return self._image[addr]

    def _read_coil(self, addr):
        if addr not in self._image:
            if addr in (COIL_REQUEST_MODE, COIL_RELEASE_MODE, COIL_DOOR_HOLD, COIL_HEARTBEAT):
                return 0  # momentary command coils always read back low
            raise PortError(f"no coil at {addr:#04x}")
        return self._image[addr]
