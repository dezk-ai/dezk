#!/usr/bin/env python3
"""Exercise saved-history and failed-turn recovery in isolated browsers.

HTTP responses are synthetic and no demo or model service is used.
Run with .venv/bin/python scripts/test_chat_client.py from the repository root.
"""
from pathlib import Path
from react_browser_fixture import bundle, STYLE
from playwright.sync_api import sync_playwright,expect
old='00000000-0000-4000-8000-000000000001'
new='00000000-0000-4000-8000-000000000002'
html='''<section id="bots" data-chat-enabled="true"><form id="chat-form"><textarea id="chat-text" disabled></textarea><button id="send-chat" disabled>Send</button></form><button id="new-conversation" disabled>New conversation</button><select id="chat-bot"></select><p id="chat-bot-line" hidden></p><ul id="bot-list"></ul><section id="chat-bots" class="drawer" hidden><form id="bot-form"><input id="bot-name"><textarea id="bot-instructions"></textarea><button id="bot-create">Create</button></form></section><section id="chat-schedules" hidden><ul id="chat-schedule-list"></ul></section><div id="chat-status"></div><div id="chat-error" hidden></div><div id="chat-history"></div><div id="csrf-source"><input value="csrf"></div><a id="conversation-link"></a></section>'''
html=STYLE+html.replace('<button id="new-conversation" disabled>New conversation</button>', '')
def history_page(turns):
 return {'turns': [dict(turn, cursor=i+1) for i,turn in enumerate(turns)], 'next_before': None}
script=bundle() + ';\n' + Path('frontend/tests/harness/chat.js').read_text()
with sync_playwright() as p:
 browser=p.chromium.launch(executable_path='/opt/google/chrome/chrome',headless=True,chromium_sandbox=True)
 page=browser.new_page()
 page.on('pageerror',lambda error: print('Browser page error:',error))
 requests=[]
 def route(r):
  action=r.request.url.split('/')[-1];requests.append(action)
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='create':r.fulfill(json=new)
  elif action=='history_page':r.fulfill(json=history_page([]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body='data: {"turns":[],"next_before":null}\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-client.test/**',route)
 page.goto('https://chat-client.test/#conversation='+old)
 page.add_script_tag(content=script)
 # A saved link wins over creating a replacement conversation.
 expect(page.locator('#chat-text')).to_be_enabled()
 assert page.url.endswith(old)
 assert requests.count('history_page')>=1 and requests.count('create')==0
 print('Saved link reopens without creating a replacement conversation: PASS')
 page.close()
 page=browser.new_page()
 turn={'message':old,'run':old,'text':'Synthetic failed turn','chunks':[],
       'state':'retired','outcome':'incomplete','actions':[],'actions_omitted':64,
       'failure':{'code':'provider-response-invalid','stage':'provider-response',
                  'message':'The model provider returned an unsupported or incomplete response.'}}
 cancellations=[]
 def recover_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([turn]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  elif action=='cancel':
   cancellations.append(r.request.post_data_json)
   turn['outcome']='canceled'
   r.fulfill(json={'state':'retired'})
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-recovery.test/**',recover_route)
 page.goto('https://chat-recovery.test/#conversation='+old)
 page.add_script_tag(content=script)
 # The page closes the failed turn itself (2026-09-18: early users did not
 # know what "Close failed turn" meant) and says to send the text again.
 expect(page.locator('.chat-turn-status')).to_have_text('Not answered · send it again to retry.')
 expect(page.locator('.chat-actions summary')).to_have_text('0 steps the bot took · 64 more not shown')
 expect(page.get_by_text('The model provider returned an unsupported or incomplete response.',exact=True)).to_be_visible()
 expect(page.get_by_role('button',name='Close failed turn')).to_have_count(0)
 expect(page.get_by_role('button',name='Retry')).to_be_visible()
 expect(page.locator('.chat-user')).to_have_text('Synthetic failed turn')
 page.wait_for_timeout(500)
 assert cancellations==[{'run':old}], cancellations
 # Retry puts the text back and sends it as a new turn.
 submissions=[]
 def retry_route(r):
  action=r.request.url.split('/')[-1]
  if action=='submit':
   submissions.append(r.request.post_data_json); r.fulfill(json=True)
  else: recover_route(r)
 page.unroute('https://chat-recovery.test/**'); page.route('https://chat-recovery.test/**',retry_route)
 page.get_by_role('button',name='Retry').click()
 page.wait_for_timeout(500)
 assert [s['text'] for s in submissions]==['Synthetic failed turn'], submissions
 assert submissions[0]['request']!=old
 assert cancellations==[{'run':old}], cancellations
 print('Failed turn is closed by the page and offers a retry: PASS')
 page.close()
 page=browser.new_page()
 limited=dict(turn,outcome='round_limit',chunks=['Partial findings'])
 def limited_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([limited]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-limit.test/**',limited_route)
 page.goto('https://chat-limit.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('.chat-turn-status')).to_contain_text('reached the tool-round limit')
 expect(page.locator('.chat-answer')).to_have_text('Partial findings')
 expect(page.get_by_role('button',name='Close failed turn')).to_have_count(0)
 expect(page.locator('#chat-text')).to_be_enabled()
 print('Round-limit history preserves findings and permits a new request: PASS')
 page.close()
 for mode, decision, reason, visible in (
     ('advisory', 'unavailable', 'No company alignment checker is configured.', False),
     ('advisory', 'unavailable', 'The advisory checker was unavailable.', True),
     ('advisory', 'concern', 'A concern was found.', True),
     ('required', 'hold', 'No company alignment checker is configured.', True)):
  limited['alignment'] = {'mode': mode, 'decision': decision, 'reason': reason, 'statement_version': 1}
  page=browser.new_page()
  page.route('https://chat-limit.test/**',limited_route)
  page.goto('https://chat-limit.test/#conversation='+old)
  page.add_script_tag(content=script)
  expect(page.locator('.chat-answer')).to_have_text('Partial findings')
  expect(page.locator('.chat-alignment')).to_have_count(1 if visible else 0)
  page.close()
 print('Unconfigured advisory notice is quiet; concerns and required failures remain visible: PASS')
 # Every open failed turn refuses the next one, not only the newest (a
 # 2026-09-16 conversation kept an older one above the fold); sending
 # closes each before the submit.
 page=browser.new_page()
 third='00000000-0000-4000-8000-000000000003'
 stale=[dict(turn,message=old,run=old,state='canceled',outcome='incomplete',text='Older canceled turn'),
        {'message':new,'run':new,'text':'Answered','chunks':['Yes.'],'state':'retired','outcome':'completed','actions':[]},
        dict(turn,message=third,run=third,outcome='incomplete',text='Newer failed turn')]
 closed=[];submits=[]
 def stale_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page(stale))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  elif action=='cancel':
   closed.append(r.request.post_data_json['run'])
   for item in stale:
    if item['run']==closed[-1]:item['outcome']='canceled'
   r.fulfill(json={'state':'retired'})
  elif action=='submit':
   submits.append(r.request.post_data_json['text']);r.fulfill(json={'message':third,'run':third})
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-stale.test/**',stale_route)
 page.goto('https://chat-stale.test/#conversation='+old)
 page.add_script_tag(content=script)
 # Both open failed turns are closed by the page on sight, once each, and a
 # send afterwards closes nothing twice.
 expect(page.get_by_role('button',name='Retry')).to_have_count(2)
 page.wait_for_timeout(600)
 assert sorted(closed)==[old,third],closed
 page.locator('#chat-text').fill('Next question')
 page.locator('#send-chat').click()
 page.wait_for_timeout(600)
 assert sorted(closed)==[old,third],closed
 assert submits==['Next question'],submits
 print('Open failed turns are closed once by the page; sending closes nothing twice: PASS')
 page.close()
 # A denied closure cannot be swallowed and followed by another doomed turn.
 page=browser.new_page()
 blocked=dict(turn,message=old,run=old,state='canceled',outcome='incomplete')
 refused=[]
 def denied_close_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([blocked]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  elif action=='cancel':r.fulfill(status=409,json={'error':'Closure unavailable.'})
  elif action=='submit':refused.append(True);r.fulfill(json={'message':new,'run':new})
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-close-denied.test/**',denied_close_route)
 page.goto('https://chat-close-denied.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('#chat-text')).to_be_enabled()
 expect(page.locator('.chat-turn-status')).to_have_text('Not answered · send it again to retry.')
 expect(page.locator('#chat-error')).to_be_visible()  # the page's own closure was refused
 page.locator('#chat-text').fill('Keep this unsent question')
 page.locator('#send-chat').click()
 expect(page.locator('#chat-error')).to_be_visible()
 expect(page.locator('#chat-text')).to_have_value('Keep this unsent question')
 expect(page.locator('#send-chat')).to_be_enabled()
 assert refused==[],refused
 print('Canceled unfinished history stays recoverable; denied closure blocks submission: PASS')
 page.close()
 # ADR 0039: the interface names the party for every record and never claims the
 # subject performed an action or that the answer cites what it did not read.
 page=browser.new_page()
 attributed={'message':old,'run':old,'text':'What is the margin?','chunks':['Margin is 75.'],
             'state':'retired','outcome':'completed','actions':[
              {'round':1,'type':'tool_call','name':'connector.drive.read','origin':'host-observed',
               'text':'{"file_id":"f1"}','truncated':False},
              {'round':1,'type':'tool_result','name':'connector.drive.read','origin':'host-observed',
               'text':'revenue 120 costs 45','truncated':False},
              {'round':1,'type':'tool_result','name':'terminal.run','origin':'guest-declared',
               'text':'ok','truncated':False}],
             'sources':['drive:file/f1@version/7','mail:message/m1@history/9'],
             'citations':['drive:file/f1@version/7'],
             'connector_health':[{'name':'connector.mail.search','outcome':'empty'},
                                 {'name':'connector.drive.read','outcome':'missing-permission'}]}
 feedback_requests=[]
 def attributed_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([attributed]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  elif action=='feedback':
   feedback_requests.append(r.request.post_data_json)
   attributed['feedback']={'rating':feedback_requests[-1]['rating'],
                           'comment':feedback_requests[-1]['comment']}
   r.fulfill(json=attributed['feedback'])
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-attribution.test/**',attributed_route)
 page.goto('https://chat-attribution.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('.chat-sources summary')).to_have_text(
  '2 sources read by the host under your grant, 1 cited in the answer')
 sources=page.locator('.chat-source')
 expect(sources.nth(0)).to_have_text('drive:file/f1@version/7 · cited')
 expect(sources.nth(1)).to_have_text('mail:message/m1@history/9 · read, not cited')
 actions=page.locator('.chat-action')
 expect(actions.nth(0)).not_to_contain_text('chosen by')
 expect(actions.nth(1)).not_to_contain_text('host')
 expect(actions.nth(2)).to_contain_text('the bot said it did this; not confirmed')
 health=page.locator('.chat-connector-health')
 expect(health.nth(0)).to_have_text('Connected account: The connector returned no matching items.')
 expect(health.nth(1)).to_contain_text('did not grant the permission')
 body=page.locator('#chat-history').inner_text()
 for refused in ['You read','you sent','Your bot read','on your behalf']:
  assert refused not in body, refused
 print('History names the acting party and separates cited from merely read sources: PASS')
 feedback=page.locator('.chat-feedback')
 expect(feedback.locator('.feedback-editor')).to_be_hidden()
 feedback.get_by_role('button',name='Useful answer',exact=True).click()
 expect(feedback.locator('.feedback-status')).to_have_text('Saved')
 feedback.locator('textarea').fill('The cited answer resolved my question.')
 feedback.get_by_role('button',name='Save feedback').click()
 expect(feedback.locator('.feedback-editor')).to_be_hidden()
 expect(feedback.get_by_role('button',name='Useful answer',exact=True)).to_have_attribute('aria-pressed','true')
 assert feedback_requests==[
  {'conversation':old,'message':old,'rating':'useful','comment':''},
  {'conversation':old,'message':old,'rating':'useful','comment':'The cited answer resolved my question.'}]
 feedback.get_by_role('button',name='Not useful answer',exact=True).click()
 expect(feedback.locator('.feedback-status')).to_have_text('Saved')
 feedback.locator('select').select_option('missing-source')
 feedback.get_by_role('button',name='Save feedback').click()
 expect(feedback.locator('.feedback-editor')).to_be_hidden()
 assert feedback_requests[-1]['rating']=='missing-source'
 print('Completed-answer feedback sends only the closed private record: PASS')
 page.close()
 page=browser.new_page()
 # A cited source with no read record is a contradiction the history should not
 # produce; if it ever appears the interface says so instead of hiding it.
 unread=dict(attributed,sources=[],citations=['drive:file/f9@version/1'])
 def unread_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([unread]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-unread.test/**',unread_route)
 page.goto('https://chat-unread.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('.chat-sources')).to_have_text(
  'The answer cites sources this turn has no record of reading.')
 print('An answer citing an unread source is surfaced, not hidden: PASS')
 page.close()
 # An idle tab whose sign-in ended (suspension, sign-out elsewhere): the stream
 # is refused and the page says so without waiting for the next send.
 page=browser.new_page()
 def ended_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':
   r.fulfill(status=401,json={'error':'Your sign-in has ended. Sign in again.','signed_out':True}) if ended_route.authorized else r.fulfill(json={'csrf':'published'})
   ended_route.authorized=True
  elif action=='history_page':r.fulfill(json=history_page([]))
  elif action=='stream_page':r.fulfill(status=404)
  else:r.fulfill(content_type='text/html',body=html)
 ended_route.authorized=False
 page.route('https://chat-ended.test/**',ended_route)
 page.goto('https://chat-ended.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('#chat-status')).to_have_text('Signed out')
 expect(page.locator('#chat-error')).to_contain_text('sign-in has ended')
 print('An idle tab learns its sign-in ended from the refused stream: PASS')
 page.close()
 # A host error page on authorize (a locked database) is waited out, never
 # read as the end of the sign-in.
 page=browser.new_page()
 errors=[]
 def erroring_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':
   errors.append(1)
   r.fulfill(json={'csrf':'published'}) if len(errors)>1 else r.fulfill(status=500,content_type='text/html',body='<h1>Server Error (500)</h1>')
  elif action=='history_page':r.fulfill(json=history_page([]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body='data: {"turns":[],"next_before":null}\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-error.test/**',erroring_route)
 page.goto('https://chat-error.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('#chat-text')).to_be_enabled(timeout=15000)
 assert len(errors)>=2
 print('A host error page on authorize is waited out, not read as sign-out: PASS')
 page.close()
 # The rail switches between bots without losing their conversations: the
 # first switch to a bot starts its conversation, a switch back reopens the
 # one the page had (the bot's id arrives as ``bot`` in conversation_bot).
 page=browser.new_page()
 rail_html=html.replace('<section id="bots"','<ul id="bot-list"></ul><section id="bots"')
 created,opened=[],[]
 def rail_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='create':
   body=r.request.post_data_json or {}
   created.append(body.get('bot'));r.fulfill(json=new if body.get('bot')=='b2' else old)
  elif action=='history_page':opened.append((r.request.post_data_json or {}).get('conversation'));r.fulfill(json=history_page([]))
  elif action=='bots':r.fulfill(json=[{'id':'b1','name':'Assistant','default':True},{'id':'b2','name':'Chief of Staff','instructions':'Be the boss'}])
  elif action=='conversation_bot':
   which=(r.request.post_data_json or {}).get('conversation')
   r.fulfill(json={'bot':'b2' if which==new else 'b1','bot_version':'v','name':'Chief of Staff' if which==new else 'Assistant'})
  elif action=='schedules':r.fulfill(json=[])
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body='data: {"turns":[],"next_before":null}\n\n')
  else:r.fulfill(content_type='text/html',body=rail_html)
 page.route('https://chat-rail.test/**',rail_route)
 page.goto('https://chat-rail.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('#chat-text')).to_be_enabled()
 expect(page.locator('#bot-list .bot-item')).to_have_count(2)
 expect(page.locator('#chat-bot-line')).to_have_text('Assistant')
 page.locator('#bot-list .bot-item[data-bot="b2"]').click()
 expect(page.locator('#chat-bot-line')).to_have_text('Chief of Staff')
 assert page.url.endswith(new) and created==['b2'],(page.url,created)
 page.locator('#bot-list .bot-item[data-bot="b1"]').click()
 expect(page.locator('#chat-bot-line')).to_have_text('Assistant')
 assert page.url.endswith(old) and created==['b2'],(page.url,created)
 page.locator('#bot-list .bot-item[data-bot="b2"]').click()
 expect(page.locator('#chat-bot-line')).to_have_text('Chief of Staff')
 assert page.url.endswith(new) and created==['b2'],(page.url,created)
 print('Switching bots keeps each bot\'s conversation: PASS')
 page.close()
 page=browser.new_page()
 long_url='https://news.example.test/rss/articles/'+'abc123'*80+'?edition=us&lang=en'
 answer=('Read [Oracle news](https://news.example.test/story_(update)?a=1&b=2).\n'
         +long_url+'.\n'
         '**[Company](https://company.example.test/news)**\n'
         '<img src=x onerror="window.injected=true"> [bad](javascript:alert(1)) '
         '[data](data:text/html,bad) https://user:secret@evil.example.test/\n'
         'Another plain URL: https://plain.example.test/path).')
 linked={'message':old,'run':old,'text':'Synthetic links','chunks':[answer[:40],answer[40:]],
         'state':'retired','outcome':'completed','actions':[]}
 def link_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([linked]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-links.test/**',link_route)
 page.context.route('https://news.example.test/**',lambda r:r.fulfill(body='Synthetic destination'))
 page.goto('https://chat-links.test/#conversation='+old)
 page.add_script_tag(content=script)
 links=page.locator('.chat-answer a')
 expect(links).to_have_count(4)
 expect(links.nth(0)).to_have_text('Oracle news')
 expect(links.nth(0)).to_have_attribute('href','https://news.example.test/story_(update)?a=1&b=2')
 expect(links.nth(1)).to_have_text('news.example.test')
 expect(links.nth(1)).to_have_attribute('href',long_url)
 expect(links.nth(1)).to_have_attribute('title',long_url)
 expect(page.locator('.chat-answer strong a')).to_have_text('Company')
 expect(links.nth(3)).to_have_attribute('href','https://plain.example.test/path')
 expect(page.locator('.chat-answer img, .chat-answer script')).to_have_count(0)
 assert page.evaluate('window.injected') is None
 for a in links.all():
  expect(a).to_have_attribute('target','_blank')
  expect(a).to_have_attribute('rel','noopener noreferrer')
 with page.expect_popup() as popup_info:
  links.nth(0).click()
 popup=popup_info.value
 popup.wait_for_load_state()
 assert popup.url=='https://news.example.test/story_(update)?a=1&b=2'
 assert popup.evaluate('window.opener === null')
 popup.close()
 # A plain URL alone also renders as a link without other Markdown marks.
 linked['chunks']=['https://plain.example.test/only']
 page.reload()
 page.add_script_tag(content=script)
 expect(page.locator('.chat-answer a')).to_have_count(1)
 expect(page.locator('.chat-answer a')).to_have_text('plain.example.test')
 print('Answer links are compact, clickable, isolated, and never executable markup: PASS')
 page.close()
 # Choosing a bot from the rail while the host refuses its remembered
 # conversation (a restarted host still publishing this login) keeps the
 # pointer and retries; it neither forgets the conversation nor creates an
 # empty replacement (every restart lost the rail's history, 2026-09-20).
 page=browser.new_page()
 bot_b='00000000-0000-4000-8000-00000000000b'
 reads={'refused':0,'created':0}
 def rail_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='bots':r.fulfill(json=[{'id':'default','name':'Default','default':True},{'id':bot_b,'name':'Bot B'}])
  elif action=='history_page':
   if r.request.post_data_json['conversation']==third and reads['refused']<3:
    reads['refused']+=1; r.fulfill(status=404,json={'error':'Not found.'})
   else: r.fulfill(json=history_page([]))
  elif action=='create':reads['created']+=1;r.fulfill(json=new)
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-rail.test/**',rail_route)
 page.goto('https://chat-rail.test/#conversation='+old)
 page.evaluate(f"localStorage.setItem('ap.last.{bot_b}', '{third}')")
 page.add_script_tag(content=script)
 expect(page.locator('#chat-text')).to_be_enabled()
 page.locator('button.bot-item[data-bot="'+bot_b+'"]').click()
 expect(page.locator('#chat-status')).to_have_text('Connecting to your conversations…')
 page.wait_for_url('**/#conversation='+third)
 expect(page.locator('#chat-text')).to_be_enabled(timeout=10000)
 assert reads['refused']==3 and reads['created']==0, reads
 assert page.evaluate(f"localStorage.getItem('ap.last.{bot_b}')")==third
 print('A refused read keeps the remembered conversation and retries instead of replacing it: PASS')
 page.close()
 # A visit to the site root reopens the conversation last open in this
 # browser; only a browser that remembers none creates one (the default bot's
 # history never showed: each visit created and remembered an empty one, 2026-09-21).
 page=browser.new_page()
 opened={'created':0,'history':[]}
 def root_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='bots':r.fulfill(json=[{'id':'default','name':'Default','default':True}])
  elif action=='conversation_bot':r.fulfill(json={'bot':'default','bot_version':None,'name':'Default'})
  elif action=='history_page':opened['history'].append(r.request.post_data_json['conversation']);r.fulfill(json=history_page([]))
  elif action=='create':opened['created']+=1;r.fulfill(json=new)
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-root.test/**',root_route)
 page.goto('https://chat-root.test/')
 page.evaluate(f"localStorage.setItem('ap.last.conversation', '{third}')")
 page.add_script_tag(content=script)
 expect(page.locator('#chat-text')).to_be_enabled()
 assert page.url.endswith(third) and opened['created']==0, (page.url, opened)
 assert page.evaluate("localStorage.getItem('ap.last.default')")==third
 page.close()
 page=browser.new_page()
 page.route('https://chat-root.test/**',root_route)
 page.goto('https://chat-root.test/')
 page.add_script_tag(content=script)
 expect(page.locator('#chat-text')).to_be_enabled()
 assert page.url.endswith(new) and opened['created']==1, (page.url, opened)
 assert page.evaluate("localStorage.getItem('ap.last.conversation')")==new
 print('The site root reopens the last conversation and creates one only without a memory: PASS')
 page.close()
 # An unverified answer (a write or read the turn never made) is shown as
 # unsupported: dimmed bubble and a warning that does not deny partial actions.
 page=browser.new_page()
 invented={'message':old,'run':old,'text':'create a draft','chunks':['Created — draft (draft ID r-1)'],
           'state':'retired','outcome':'unverified','actions':[]}
 def unverified_route(r):
  action=r.request.url.split('/')[-1]
  if action=='authorize':r.fulfill(json={'csrf':'published'})
  elif action=='history_page':r.fulfill(json=history_page([invented]))
  elif action=='stream_page':r.fulfill(status=200,content_type='text/event-stream',body=': current\n\n')
  else:r.fulfill(content_type='text/html',body=html)
 page.route('https://chat-unverified.test/**',unverified_route)
 page.goto('https://chat-unverified.test/#conversation='+old)
 page.add_script_tag(content=script)
 expect(page.locator('.chat-answer.unverified')).to_have_count(1)
 expect(page.locator('.chat-turn-status.warning')).to_contain_text('Details are unavailable for this turn.')
 print('An unverified answer is dimmed with an evidence warning: PASS')
 browser.close()
