"""Canonical hotel agent tool schemas shared by provider adapters."""


def _function(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


_STRING = {"type": "string"}
_JOB_ID = {"type": "string", "pattern": "^job_[a-f0-9]{12}$"}
_ROBOT_ID = {"type": "string", "enum": ["delivery_1", "delivery_2", "logistics_1"]}

TOOL_DEFINITIONS = [
    _function(
        "create_job_batch",
        "Submit a complete staff list once. Host validates all items, then admits urgent and normal work into one priority queue.",
        {"tasks": {"type": "array", "minItems": 1, "maxItems": 50, "items": {
            "type": "object", "properties": {
                "input_index": {"type": "integer", "minimum": 1},
                "task_type": {"type": "string", "enum": ["guest_delivery", "logistics_run"]},
                "priority": {"type": "string", "enum": ["normal", "urgent"]},
                "room": {"type": ["string", "null"]}, "item_text": {"type": ["string", "null"]},
                "origin_point": {"type": ["string", "null"]}, "origin_level": {"type": ["integer", "null"]},
                "destination_point": {"type": ["string", "null"]}, "destination_level": {"type": ["integer", "null"]},
                "load_description": {"type": ["string", "null"]}, "weight_kg": {"type": ["number", "null"]},
                "is_hot": {"type": "boolean"}, "is_open": {"type": "boolean"},
                "contains_alcohol": {"type": "boolean"}, "requires_signature": {"type": "boolean"},
                "requires_id_check": {"type": "boolean"},
            }, "required": ["input_index", "task_type"], "additionalProperties": False,
        }}}, ["tasks"],
    ),
    _function(
        "create_guest_delivery",
        "Create a PMS or staff-chat guest delivery. Hard rules may clarify, reject, queue, assign, or hand off.",
        {
            "room": {"type": ["string", "null"]},
            "item_text": _STRING,
            "source": {"type": "string", "enum": ["chat", "pms"]},
            "priority": {"type": "string", "enum": ["normal", "urgent"]},
            "pms_request_id": {"type": ["string", "null"]},
            "weight_kg": {"type": ["number", "null"]},
            "is_hot": {"type": "boolean"},
            "is_open": {"type": "boolean"},
            "contains_alcohol": {"type": "boolean"},
            "requires_signature": {"type": "boolean"},
            "requires_id_check": {"type": "boolean"},
        },
        ["room", "item_text"],
    ),
    _function(
        "create_logistics_run",
        "Create a staff logistics run between allowed service points.",
        {
            "origin_point": _STRING,
            "destination_point": _STRING,
            "target_level": {"type": "integer", "minimum": 1, "maximum": 7},
            "origin_level": {"type": "integer", "minimum": 1, "maximum": 7},
            "destination_level": {"type": ["integer", "null"], "minimum": 1, "maximum": 7},
            "load_description": _STRING,
            "priority": {"type": "string", "enum": ["normal", "urgent"]},
            "requested_by": _STRING,
        },
        ["origin_point", "destination_point", "target_level", "load_description"],
    ),
    _function("cancel_job", "Cancel a job. Assigned cargo remains physically owned until recovered.", {"job_id": _JOB_ID, "reason": _STRING}, ["job_id"]),
    _function(
        "change_job",
        "Change an unassigned job; hard room and item rules are revalidated.",
        {"job_id": _JOB_ID, "room": {"type": ["string", "null"]}, "item_text": {"type": ["string", "null"]}, "load_description": {"type": ["string", "null"]}, "target_level": {"type": ["integer", "null"], "minimum": 1, "maximum": 7}},
        ["job_id"],
    ),
    _function("change_job_priority", "Raise or lower a job priority.", {"job_id": _JOB_ID, "priority": {"type": "string", "enum": ["normal", "urgent"]}}, ["job_id", "priority"]),
    _function("check_job_status", "Read one job or all jobs from live state.", {"job_id": {"type": ["string", "null"]}}, []),
    _function("check_fleet_status", "Read all robot and open-job state.", {}, []),
    _function("check_lift_status", "Read current lift controller state and reservations.", {}, []),
    _function("list_handoffs", "Read human handoff records.", {}, []),
    _function("escalate_job", "Hand a guest/service job to an appropriate human team.", {"job_id": _JOB_ID, "team": {"type": "string", "enum": ["front_desk", "housekeeping"]}, "reason": _STRING}, ["job_id", "team", "reason"]),
    _function("report_robot_fault", "Record a reported robot fault and trigger delivery/recovery handoffs.", {"robot_id": _ROBOT_ID, "fault": {"type": "string", "enum": ["blocked", "stuck", "offline", "lost"]}, "reason": _STRING, "lift_id": {"type": ["string", "null"], "enum": ["1", "2", None]}, "floor": {"type": ["integer", "null"], "minimum": 0, "maximum": 6}}, ["robot_id", "fault", "reason"]),
    _function("report_lift_fault", "Record a lift fault tied to an active job.", {"lift_id": {"type": "string", "enum": ["1", "2"]}, "job_id": _JOB_ID, "reason": _STRING}, ["lift_id", "job_id", "reason"]),
    _function("explain_decision", "Explain a past job decision from its audit history.", {"job_id": _JOB_ID}, ["job_id"]),
    _function("explain_operations_state", "Read live jobs, robots, lifts, handoffs, and exact failure reasons to explain what is happening now.", {}, []),
    _function("complete_job", "Record the physical guest-received or cart-unloaded completion event.", {"job_id": _JOB_ID, "completion": {"type": "string", "enum": ["guest_received", "cart_unloaded"]}}, ["job_id", "completion"]),
]
