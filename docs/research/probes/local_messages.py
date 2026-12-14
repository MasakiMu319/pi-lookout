"""Return a deterministic text/tool response to an isolated CC probe."""
import json


def respond(handler, req, block, serial):
    reason = 'tool_use' if block['type'] == 'tool_use' else 'end_turn'
    msg = dict(type='message', id='msg_local_' + str(serial), role='assistant', model=req['model'],
               content=[block], stop_reason=reason, stop_sequence=None, usage=dict(input_tokens=10, output_tokens=10))
    if req.get('stream'):
        events = [('message_start', {'message': dict(msg, content=[], stop_reason=None)}),
                  ('content_block_start', {'index': 0, 'content_block': dict(block, input={}) if reason == 'tool_use' else dict(block, text='')}),
                  ('content_block_delta', {'index': 0, 'delta': dict(type='input_json_delta', partial_json=json.dumps(block['input'])) if reason == 'tool_use' else dict(type='text_delta', text='local ack')}),
                  ('content_block_stop', {'index': 0}), ('message_delta', {'delta': {'stop_reason': reason, 'stop_sequence': None}, 'usage': msg['usage']}), ('message_stop', {})]
        data = ''.join(f'event: {k}\ndata: {json.dumps(dict(v, type=k))}\n\n' for k, v in events).encode()
        mime = 'text/event-stream'
    else:
        data, mime = json.dumps(msg).encode(), 'application/json'
    handler.send_response(200)
    handler.send_header('Content-Type', mime)
    handler.send_header('Content-Length', str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)
