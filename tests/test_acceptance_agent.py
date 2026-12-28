"""Provider-shaped tests prove orchestration, not live model quality."""
import json
import unittest
from app.agent import AgentAuditLog, AgentRunner, AgentTools, OpenAIResponsesAgentModel
from app.dispatch import DispatchEngine, GuestDeliveryRequest
from app.domain.constants import JobSource
from app.domain.state import SystemState
from app.robots.service import RobotService


class ScriptedProvider(OpenAIResponsesAgentModel):
    def __init__(self, callback):
        super().__init__(api_key='test-only')
        self.payloads = []
        self.callback = callback

    def _post(self, payload):
        self.payloads.append(payload)
        return self.callback(payload, len(self.payloads))


def call(name, arguments, index):
    return {'id': f'resp_{index}', 'output': [{'type': 'function_call', 'name': name, 'arguments': json.dumps(arguments), 'call_id': f'call_{index}'}]}


def answer(text='Checked.'):
    return {'id': 'resp_final', 'output_text': text}


class AgentAcceptanceTests(unittest.TestCase):
    def setup_runner(self, callback):
        state = SystemState()
        robots = RobotService()
        dispatch = DispatchEngine(state, robots)
        self.model = ScriptedProvider(callback)
        self.runner = AgentRunner(AgentTools(state, dispatch, robots), AgentAuditLog(), self.model)
        return state, dispatch

    def test_lookup_result_supplies_id_for_next_mutation(self):
        def provider(payload, index):
            if index == 1:
                return call('check_job_status', {}, index)
            if index == 2:
                jobs = json.loads(payload['input'][0]['output'])['jobs']
                selected = next(j for j in jobs if j['room'] == '304')
                return call('cancel_job', {'job_id': selected['job_id']}, index)
            return answer('Cancelled the 304 job.')
        state, dispatch = self.setup_runner(provider)
        wanted = dispatch.dispatch_guest_delivery(GuestDeliveryRequest(source=JobSource.CHAT, room='304', item_text='towels'))
        other = dispatch.dispatch_guest_delivery(GuestDeliveryRequest(source=JobSource.CHAT, room='401', item_text='towels'))
        response = self.runner.handle_message('Cancel the towel job for room 304')
        self.assertEqual(state.jobs[wanted.job_id].state.value, 'failed')
        self.assertEqual(state.jobs[other.job_id].state.value, 'assigned')
        self.assertEqual([c['provider_call_id'] for c in response.tool_calls], ['call_1', 'call_2'])

    def test_history_carries_results_and_isolated_by_conversation(self):
        self.setup_runner(lambda payload, index: call('check_job_status', {}, index) if index == 1 else answer())
        self.runner.handle_message('Check my jobs', conversation_id='alice')
        self.runner.handle_message('And why?', conversation_id='alice')
        context = self.model.payloads[2]['input']
        self.assertIn('Check my jobs', json.dumps(context))
        self.assertIn('Recorded tool results', json.dumps(context))
        self.assertIn('check_job_status', json.dumps(context))
        self.runner.handle_message('Hello', conversation_id='bob')
        self.assertEqual(self.model.payloads[3]['input'], [{'role': 'user', 'content': 'Hello'}])

    def test_infinite_tool_requests_stop_at_four_execution_rounds(self):
        self.setup_runner(lambda payload, index: call('check_job_status', {}, index))
        result = self.runner.handle_message('Keep checking forever')
        self.assertEqual(len(result.tool_calls), 4)
        self.assertEqual(len(self.model.payloads), 5)
        self.assertIn('limit', result.reply)


if __name__ == '__main__':
    unittest.main()
