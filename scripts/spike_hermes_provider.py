#!/usr/bin/env python3
"""Synthetic Hermes embedding probe; run only inside the documented sandbox."""
import argparse
import json
import os
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def main():
    if os.environ.get('PLATFORM_HERMES_SANDBOX') != 'synthetic-only':
        raise SystemExit('Use scripts/run_hermes_spike.sh for isolated execution.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scenario', choices=('text', 'tool', 'denied', 'empty-stream'), default='text')
    args = parser.parse_args()
    requests = []

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 262144 or len(requests) >= 12:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(length))
            requests.append({'path': self.path, 'roles': [m.get('role') for m in body.get('messages', [])],
                             'tools': [t['function']['name'] for t in body.get('tools', [])],
                             'synthetic_tool_result': any(m.get('role') == 'tool' and
                                 'SYNTHETIC_TOOL' in str(m.get('content', '')) for m in body.get('messages', [])),
                             'stream': body.get('stream', False)})
            if self.path != '/v1/chat/completions' or args.scenario == 'denied':
                payload = {'error': {'message': 'synthetic permanent denial', 'type': 'invalid_request_error'}}
                status = 400
            else:
                message = {'role': 'assistant', 'content': 'SYNTHETIC_DONE'}
                reason = 'stop'
                if args.scenario == 'tool' and not any(m.get('role') == 'tool' for m in body.get('messages', [])):
                    message = {'role': 'assistant', 'content': None, 'tool_calls': [{
                        'id': 'call_synthetic_1', 'type': 'function', 'function': {
                            'name': 'terminal', 'arguments': json.dumps({'command': 'printf SYNTHETIC_TOOL', 'timeout': 5})}}]}
                    reason = 'tool_calls'
                payload = {'id': 'synthetic', 'object': 'chat.completion', 'created': 1,
                           'model': 'platform-fixed', 'choices': [{'index': 0, 'message': message,
                           'finish_reason': reason}], 'usage': {'prompt_tokens': 100,
                           'completion_tokens': 10, 'total_tokens': 110}}
                status = 200
            encoded = json.dumps(payload).encode()
            streaming = status == 200 and body.get('stream')
            if streaming:
                delta = dict(message)
                for index, call in enumerate(delta.get('tool_calls', [])):
                    call['index'] = index
                chunk = {'id': 'synthetic', 'object': 'chat.completion.chunk', 'created': 1,
                         'model': 'platform-fixed', 'choices': [{'index': 0, 'delta': delta,
                         'finish_reason': None}]}
                final = {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': reason}],
                         'usage': payload['usage']}
                encoded = (f'data: {json.dumps(chunk)}\n\ndata: {json.dumps(final)}\n\ndata: [DONE]\n\n').encode()
                if args.scenario == 'empty-stream':
                    encoded = b'data: [DONE]\n\n'
            self.send_response(status)
            self.send_header('Content-Type', 'text/event-stream' if streaming else 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    from run_agent import AIAgent
    server = ThreadingHTTPServer(('127.0.0.1', 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        agent = AIAgent(base_url=f'http://127.0.0.1:{server.server_port}/v1',
                        api_key='synthetic-placeholder', provider='custom',
                        api_mode='chat_completions', model='platform-fixed',
                        enabled_toolsets=['terminal'] if args.scenario == 'tool' else [],
                        max_iterations=2, max_tokens=128, run_budget_seconds=15,
                        skip_memory=True, skip_context_files=True, skip_background_review=True,
                        save_trajectories=False, quiet_mode=True)
        result = agent.run_conversation('Reply to this synthetic compatibility probe.')
        print(json.dumps({'scenario': args.scenario, 'requests': requests,
                          'final_response': result.get('final_response'),
                          'request_dump_count': len(list(Path(os.environ['HERMES_HOME']).rglob('request_dump_*.json'))),
                          'production_qualification': False}))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
