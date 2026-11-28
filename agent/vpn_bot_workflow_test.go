package agent

import (
	"os/exec"
	"testing"
)

func TestBotCombinedSubscriptionWorkflow(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed")
	}
	script := `
import builtins, io, json, runpy
from unittest.mock import patch
real_open = builtins.open
def open_config(path, *args, **kwargs):
    if path == '/etc/vpnkit/alert.env': return io.StringIO('TG_TOKEN=test\nTG_CHATS=123\n')
    return real_open(path, *args, **kwargs)
with patch('builtins.open', open_config):
    scope = runpy.run_path('vpn-bot/files/vpn-bot.py')
g = scope['on_callback'].__globals__
sent, commands = [], []
g['api'] = lambda *args, **kwargs: None
g['send'] = lambda *args: sent.append(args)
g['run'] = lambda cmd, **kwargs: (commands.append(cmd) or (0, json.dumps({'amnezia_url': 'https://example.test/profile'})))
with patch('os.path.isfile', return_value=True):
    scope['on_callback']({'id':'1', 'data':'add', 'message':{'chat':{'id':123}}})
    assert sent[-1][1] == 'Какую подписку создать?'
    scope['on_callback']({'id':'2', 'data':'add:awg', 'message':{'chat':{'id':123}}})
    prompt = sent[-1][1]
    scope['on_message']({'chat':{'id':123}, 'text':'alice', 'reply_to_message':{'text':prompt}})
assert commands[0][1:] == ['add-local-awg', 'alice']
assert 'https://example.test/profile' in sent[-1][1]
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("bot workflow: %v\n%s", err, out)
	}
}

func TestPanelPaymentReminders(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed")
	}
	script := `
import datetime, io, pathlib, runpy, tempfile
from unittest.mock import patch
scope = runpy.run_path('vpn-panel/files/vpn-panel.py')
g = scope['reminders'].__globals__
class Clock(datetime.datetime):
    current = datetime.datetime(2025, 2, 28, 10, 0)
    @classmethod
    def now(cls, tz=None): return cls.current
class Response(io.BytesIO):
    pass
with tempfile.TemporaryDirectory() as work:
    g['DB'] = pathlib.Path(work) / 'panel.db'
    g['settings'] = lambda: ('test-token', {123})
    g['clients'] = lambda: {'alice': {'uuid': 'id'}}
    with scope['database']() as db:
        db.execute('INSERT INTO payment VALUES (?, ?, ?, NULL)', ('id', 31, 123))
    requests = []
    def request(*args, **kwargs):
        requests.append(kwargs['data'])
        return Response(b'{"ok":true}')
    with patch.object(g['dt'], 'datetime', Clock), patch.object(g['urllib'].request, 'urlopen', request):
        Clock.current = datetime.datetime(2025, 2, 28, 9, 59)
        scope['reminders']()
        assert not requests
        Clock.current = datetime.datetime(2025, 2, 28, 10, 0)
        scope['reminders']()
        scope['reminders']()
        assert len(requests) == 1
        with scope['database']() as db:
            assert db.execute('SELECT sent_month FROM payment').fetchone()[0] == '2025-02'
        Clock.current = datetime.datetime(2025, 3, 31, 10, 0)
        with patch.object(g['urllib'].request, 'urlopen', side_effect=OSError('offline')):
            scope['reminders']()
        with scope['database']() as db:
            assert db.execute('SELECT sent_month FROM payment').fetchone()[0] == '2025-02'
        scope['reminders']()
        assert len(requests) == 2
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("payment reminders: %v\n%s", err, out)
	}
}

func TestBotAIVPNWorkflow(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed")
	}
	script := `
import builtins, io, runpy
from unittest.mock import patch
real_open = builtins.open
def open_config(path, *args, **kwargs):
    if path == '/etc/vpnkit/alert.env': return io.StringIO('TG_TOKEN=test\nTG_CHATS=123\n')
    return real_open(path, *args, **kwargs)
with patch('builtins.open', open_config): scope = runpy.run_path('vpn-bot/files/vpn-bot.py')
g = scope['on_message'].__globals__
sent, calls = [], []
g['send'] = lambda *args: sent.append(args)
g['api'] = lambda *args, **kwargs: None
def run(cmd, **kwargs):
    calls.append(cmd)
    if cmd[-2] == '--add-client': return (0, 'created\naivpn://fixture-secret\n')
    if cmd[-2] == '--show-client': return (0, 'aivpn://fixture-secret\n')
    return (0, 'removed')
g['run'] = run
with patch('os.path.isfile', return_value=True), patch('os.access', return_value=True):
    scope['on_message']({'chat':{'id':123}, 'from':{'id':123}, 'text':'alice', 'reply_to_message':{'text':'Имя нового клиента AIVPN:'}})
    assert calls[-1][-2:] == ['--add-client', 'alice'] and 'aivpn://fixture-secret' in sent[-1][1]
    before = len(calls)
    scope['on_message']({'chat':{'id':123}, 'from':{'id':123}, 'text':'alice', 'reply_to_message':{'text':'ID клиента AIVPN для отзыва:'}})
    assert len(calls) == before
    ident = '0123456789abcdef'
    scope['on_message']({'chat':{'id':123}, 'from':{'id':123}, 'text':ident, 'reply_to_message':{'text':'ID клиента AIVPN для отзыва:'}})
    assert len(calls) == before and 'Отозвать' in sent[-1][1]
    scope['on_callback']({'id':'1', 'from':{'id':123}, 'data':'ai:confirm:'+ident, 'message':{'chat':{'id':123}}})
    assert calls[-1][-2:] == ['--remove-client', ident]
    before = len(calls)
    scope['on_callback']({'id':'2', 'from':{'id':123}, 'data':'ai:confirm:'+ident, 'message':{'chat':{'id':-456}}})
    assert len(calls) == before
    g['run'] = lambda *a, **k: (1, 'sensitive detail')
    scope['aivpn_result'](123, 'show-client', ident)
    assert 'sensitive detail' not in sent[-1][1] and 'не выполнена' in sent[-1][1]
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("AIVPN workflow: %v\n%s", err, out)
	}
}

func TestBotTelegramProxyWorkflow(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed")
	}
	script := `
import builtins, io, runpy
from unittest.mock import patch
real_open = builtins.open
def open_config(path, *args, **kwargs):
    if path == '/etc/vpnkit/alert.env': return io.StringIO('TG_TOKEN=test\nTG_CHATS=123\n')
    return real_open(path, *args, **kwargs)
with patch('builtins.open', open_config): scope = runpy.run_path('vpn-bot/files/vpn-bot.py')
g = scope['on_callback'].__globals__
sent, calls = [], []
g['send'] = lambda *args: sent.append(args)
g['api'] = lambda *args, **kwargs: None
def run(cmd, **kwargs):
    calls.append(cmd)
    return (0, '{"https":"https://t.me/proxy?secret=fixture"}')
g['run'] = run
def callback(data, chat=123):
    scope['on_callback']({'id':'1', 'from':{'id':123}, 'data':data, 'message':{'chat':{'id':chat}}})
with patch('os.path.isfile', return_value=True):
    callback('ta:alice')
    assert calls[-1][1:] == ['tg-add', 'alice'] and 'fixture' in sent[-1][1]
    before = len(calls)
    callback('td:alice')
    assert len(calls) == before and 'Удалить' in sent[-1][1]
    callback('tD:alice')
    assert calls[-1][1:] == ['tg-del', 'alice']
    before = len(calls)
    callback('ta:alice', -456)
    assert len(calls) == before
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("Telegram proxy workflow: %v\n%s", err, out)
	}
}

func TestBotCSQTTWorkflow(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed")
	}
	script := `
import builtins, io, runpy
from unittest.mock import patch
real_open = builtins.open
def open_config(path, *args, **kwargs):
    values = {'/etc/vpnkit/alert.env':'TG_TOKEN=test\nTG_CHATS=123\n',
              '/etc/csqtt/csqtt.env':'CSQTT_MAIN_PASSWORD=master-fixture\n',
              '/etc/systemd/system/csqtt.service':'ExecStart=/usr/local/bin/csqtt --listen 0.0.0.0:46000 --web-port 47002 --config-dir /etc/csqtt\n'}
    return io.StringIO(values[path]) if path in values else real_open(path, *args, **kwargs)
with patch('builtins.open', open_config): scope = runpy.run_path('vpn-bot/files/vpn-bot.py')
g = scope['csqtt_action'].__globals__
sent, calls = [], []
g['send'] = lambda *args: sent.append(args)
g['api'] = lambda *args, **kwargs: None
clients = [{'name':'Владелец','password':'new-master','link':'secret-master'},
           {'name':'legacy','password':'master-fixture','link':'secret-master'},
           {'name':'alice','password':'client-secret','link':'csqtt://client-link','active':True}]
def call(method, path, body=None):
    calls.append((method,path,body))
    if method == 'GET': return clients
    if body: return {'link':'csqtt://new-link'}
    return {}
g['csqtt_call'] = call
with patch('builtins.open', open_config):
    assert scope['csqtt_config']() == ('master-fixture', 47002)
    assert scope['csqtt_clients']() == clients[2:]
    scope['csqtt_action'](123, 'cs:list')
    assert 'master' not in repr(sent[-1]) and 'client-secret' not in repr(sent[-1])
    ident = scope['csqtt_id'](clients[2])
    scope['csqtt_action'](123, 'cs:delete:' + ident)
    assert calls[-1][0] == 'GET'
    scope['csqtt_action'](123, 'cs:confirm:' + ident)
    assert calls[-1][:2] == ('DELETE', '/api/clients/client-secret')
    old = len(calls)
    owner = scope['csqtt_id'](clients[0])
    scope['csqtt_action'](123, 'cs:confirm:' + owner)
    assert len(calls) == old + 1 and calls[-1][0] == 'GET'
    scope['on_message']({'chat':{'id':123}, 'from':{'id':123}, 'text':'bob', 'reply_to_message':{'text':'Имя нового клиента CSQTT:'}})
    assert calls[-1] == ('POST', '/api/clients', {'name':'bob','days':0,'hash':'','workers':0})
    assert 'csqtt://new-link' in sent[-1][1]
    old = len(calls)
    scope['on_callback']({'id':'1', 'from':{'id':123}, 'data':'cs:confirm:'+ident, 'message':{'chat':{'id':-1}}})
    assert len(calls) == old
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("CSQTT workflow: %v\n%s", err, out)
	}
}
