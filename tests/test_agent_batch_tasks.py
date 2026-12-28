import unittest

from app.agent import AgentAuditLog, AgentRunner, AgentTools, PlannedToolCall
from app.dispatch import DispatchEngine
from app.domain.state import SystemState
from app.robots.service import RobotService


class AgentBatchTests(unittest.TestCase):
    def setup_runner(self, model=None):
        state, robots = SystemState(), RobotService()
        runner = AgentRunner(AgentTools(state, DispatchEngine(state, robots), robots),
            AgentAuditLog(), model=model)
        return runner, state

    def test_offline_numbered_list_uses_one_batch_call(self):
        runner, state = self.setup_runner()
        reply = runner.handle_message('1. Send towels to room 304\n2. Urgent deliver water to room 305',
            conversation_id='c', client_message_id='m')
        self.assertEqual([call['name'] for call in reply.tool_calls], ['create_job_batch'])
        self.assertEqual(len(state.jobs), 2)
        self.assertIn('Item 1', reply.reply)
        self.assertIn('Item 2', reply.reply)
        again = runner.handle_message('1. Send towels to room 304\n2. Urgent deliver water to room 305',
            conversation_id='c', client_message_id='m')
        self.assertEqual(len(state.jobs), 2)
        self.assertEqual(reply.tool_calls[0]['result']['batch_id'], again.tool_calls[0]['result']['batch_id'])

    def test_sequential_single_calls_for_list_are_refused(self):
        class Sequential:
            def plan(self, message, tool_names):
                return [PlannedToolCall('create_guest_delivery',
                    {'room': '304', 'item_text': 'towels'})]
            def answer(self, message, results, errors):
                return errors[0] if errors else 'done'
        runner, state = self.setup_runner(Sequential())
        reply = runner.handle_message('1. Send towels to room 304\n2. Send water to room 305')
        self.assertFalse(state.jobs)
        self.assertIn('create_job_batch', reply.reply)

    def test_offline_parser_honors_per_line_negation(self):
        runner, state = self.setup_runner()
        reply = runner.handle_message('All tasks urgent:\n1. Send towels to room 304\n2. Not urgent, send water to room 305',
            conversation_id='c', client_message_id='priority')
        receipt = reply.tool_calls[0]['result']
        self.assertEqual(receipt['dispatch_order'], [1, 2])
        self.assertEqual([item['priority'] for item in receipt['results']], ['urgent', 'normal'])
        self.assertEqual(len(state.jobs), 2)


if __name__ == '__main__':
    unittest.main()
