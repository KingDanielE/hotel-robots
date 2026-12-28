import unittest
import tempfile
from pathlib import Path

from app.dispatch import DispatchEngine
from app.dispatch.batch import BatchDispatchService, BatchValidationError
from app.domain.constants import JobState, RobotState
from app.domain.state import SystemState
from app.robots.service import RobotService


def delivery(index, room, item='towels', priority='normal'):
    return {'input_index': index, 'task_type': 'guest_delivery', 'room': room,
        'item_text': item, 'priority': priority}


class BatchDispatchTests(unittest.TestCase):
    def setup_service(self):
        state, robots = SystemState(), RobotService()
        return state, robots, BatchDispatchService(state, DispatchEngine(state, robots), robots)

    def test_urgent_group_dispatches_first_and_original_sequence_survives(self):
        state, robots, service = self.setup_service()
        receipt = service.create([delivery(1, '304'), delivery(2, '305', priority='urgent'),
            delivery(3, '306')], conversation_id='c', client_message_id='m')
        self.assertEqual(receipt['dispatch_order'], [2, 1, 3])
        self.assertEqual([row['input_index'] for row in receipt['results']], [1, 2, 3])
        self.assertEqual([row['action'] for row in receipt['results']], ['assigned', 'assigned', 'queued'])
        self.assertEqual(receipt['results'][1]['robot_id'], 'delivery_1')
        self.assertEqual([state.jobs[row['job_id']].dispatch_sequence for row in receipt['results']], [1, 2, 3])
        self.assertEqual(state.validate_invariants(), [])

    def test_missing_detail_blocks_whole_list(self):
        state, robots, service = self.setup_service()
        receipt = service.create([delivery(1, '304'), delivery(2, None)],
            conversation_id='c', client_message_id='m')
        self.assertEqual(receipt['submission_status'], 'needs_clarification')
        self.assertEqual([row['action'] for row in receipt['results']],
            ['not_submitted', 'needs_clarification'])
        self.assertFalse(state.jobs)
        self.assertFalse(state.batch_receipts)

    def test_rejection_does_not_discard_valid_item(self):
        state, robots, service = self.setup_service()
        receipt = service.create([delivery(1, '304', 'ice bucket'), delivery(2, '305')],
            conversation_id='c', client_message_id='m')
        self.assertEqual(receipt['results'][0]['action'], 'rejected')
        self.assertEqual(receipt['results'][1]['action'], 'assigned')
        self.assertEqual(len(state.jobs), 1)

    def test_replay_returns_same_receipt_and_changed_payload_conflicts(self):
        state, robots, service = self.setup_service()
        rows = [delivery(1, '304')]
        first = service.create(rows, conversation_id='c', client_message_id='m')
        second = service.create(rows, conversation_id='c', client_message_id='m')
        self.assertEqual(first, second)
        self.assertEqual(len(state.jobs), 1)
        with self.assertRaises(BatchValidationError):
            service.create([delivery(1, '305')], conversation_id='c', client_message_id='m')
        self.assertEqual(len(state.jobs), 1)

    def test_busy_robots_hand_urgent_work_to_housekeeping(self):
        state, robots, service = self.setup_service()
        for robot in state.robots.values():
            robot.state = RobotState.BUSY
        receipt = service.create([delivery(1, '304', priority='urgent')],
            conversation_id='c', client_message_id='m')
        self.assertEqual(receipt['results'][0]['action'], 'handed_off')
        self.assertEqual(receipt['results'][0]['team'], 'housekeeping')
        self.assertEqual(state.jobs[receipt['results'][0]['job_id']].state, JobState.WITH_HUMAN)
        self.assertEqual(len(state.handoffs), 1)
        self.assertEqual(service.create([delivery(1, '304', priority='urgent')],
            conversation_id='c', client_message_id='m'), receipt)
        self.assertEqual(len(state.handoffs), 1)

    def test_commit_failure_rolls_back_jobs_and_receipt(self):
        state, robots, service = self.setup_service()
        def fail():
            raise RuntimeError('injected commit failure')
        service.dispatch.promote_queued_jobs = fail
        with self.assertRaises(RuntimeError):
            service.create([delivery(1, '304'), delivery(2, '305')],
                conversation_id='c', client_message_id='m')
        self.assertFalse(state.jobs)
        self.assertFalse(state.batch_receipts)
        self.assertEqual(state.next_dispatch_sequence, 1)
        self.assertTrue(all(bot.current_job_id is None for bot in robots.robots.values()))

    def test_committed_receipt_replays_after_restart(self):
        from app.agent.runner import HeuristicAgentModel
        from app.operations.runtime import create_runtime
        from tests.e2e.harness import DeterministicLift
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'batch.sqlite3')
            lifts = {key: DeterministicLift(key) for key in ('1', '2')}
            runtime = create_runtime(database_path=path, agent_model=HeuristicAgentModel(), lift_clients=lifts)
            try:
                first = runtime.agent_runner.handle_message('1. Send towels to room 304\n2. Send water to room 305',
                    conversation_id='c', client_message_id='m')
                receipt = first.tool_calls[0]['result']
                runtime.operations.close()
                restored = create_runtime(database_path=path, agent_model=HeuristicAgentModel(), lift_clients=lifts)
                try:
                    replay = restored.agent_runner.handle_message('1. Send towels to room 304\n2. Send water to room 305',
                        conversation_id='c', client_message_id='m')
                    self.assertEqual(replay.tool_calls[0]['result'], receipt)
                    self.assertEqual(len(restored.state.jobs), 2)
                finally:
                    restored.operations.close()
            finally:
                runtime.operations._closed.set()


if __name__ == '__main__':
    unittest.main()
