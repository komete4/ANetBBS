"""Exercise the real ANetTerm page script with Node and a small DOM double.

Socket.IO and xterm are doubles here: the server's event order and actual TCP
closure are covered by the web-terminal session tests. The buttons implement
disabled click semantics, so the retry must go through the page's listener.
"""
from pathlib import Path
import shutil
import subprocess

import pytest


TEMPLATE = Path(__file__).resolve().parents[1] / 'anetbbs/templates/terminal/index.html'
NODE = shutil.which('node') or shutil.which('nodejs')

HARNESS = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const template = fs.readFileSync(process.argv[1], 'utf8');
const scripts = [...template.matchAll(/<script>\s*([\s\S]+?)<\/script>/g)];
assert.equal(scripts.length, 1, 'Run the terminal page controller itself');

const elements = new Map();
function element(id) {
    if (!elements.has(id)) {
        const match = template.match(new RegExp(`<[^>]+\\bid="${id}"[^>]*>`));
        assert.ok(match, `Missing DOM element: ${id}`);
        const listeners = new Map();
        elements.set(id, {
            disabled: /\sdisabled(?=\s|=|>)/.test(match[0]),
            value: '', checked: false, textContent: '',
            addEventListener: (name, callback) => listeners.set(name, callback),
            click() {
                if (!this.disabled) {
                    assert.ok(listeners.has('click'), `${id} has no click listener`);
                    listeners.get('click').call(this);
                }
            }
        });
    }
    return elements.get(id);
}

const connect = element('btnConnect');
const disconnect = element('btnDisconnect');
const status = element('status');
element('cfg_host').value = '127.0.0.1';
element('cfg_port').value = '2233';
element('cfg_proto').value = 'raw';

let screen = '', input, creates = 0, sockets = 0;
const outgoing = [], handlers = new Map();
const socket = {
    on: (name, handler) => handlers.set(name, handler),
    emit: (name, data) => outgoing.push([name, data === undefined ? null :
        JSON.parse(JSON.stringify(data))])
};
const term = {
    write: data => { screen += data; },
    reset: () => { screen = ''; },
    focus: () => {}
};
const server = (name, data) => {
    assert.ok(handlers.has(name), `No Socket.IO handler for ${name}`);
    handlers.get(name)(data);
};
const destination = port => ({host: '127.0.0.1', port, use_ssl: false, protocol: 'raw'});

async function run() {
    const source = scripts[0][1].replace(/{{[\s\S]*?}}/g, expression => {
        if (expression.includes('terminal_mode')) return 'false';
        if (expression.includes('terminal.local_connected')) return '"Connected to this BBS"';
        throw new Error('Unrecognised template expression: ' + expression);
    });
    vm.runInNewContext(source, {
        document: {getElementById: element, querySelectorAll: () => []},
        ANetTerm: {create: options => {
            creates++;
            input = options.onInput;
            return Promise.resolve(term);
        }},
        io: namespace => {
            assert.equal(namespace, '/term');
            sockets++;
            return socket;
        }
    }, {filename: process.argv[1], timeout: 1000});
    await Promise.resolve(); // ANetTerm.create's .then installs Socket.IO handlers.
    server('connect');
    connect.click();
    assert.deepEqual(outgoing, [['term_open', destination(2233)]]);
    server('term_connected', destination(2233));
    assert.equal(connect.disabled, true);
    assert.equal(disconnect.disabled, false);
    const connectedStatus = status.textContent;

    if (process.argv[2] === 'informational') {
        const message = 'Port 25 is not allowed for the web terminal.';
        server('term_error', {message});
        assert.ok(screen.includes(message), 'The informative error is visible');
        assert.equal(status.textContent, connectedStatus);
        assert.equal(connect.disabled, true);
        assert.equal(disconnect.disabled, false);
        connect.click(); // A disabled button cannot replace the healthy session.
        input('still connected');
        assert.deepEqual(outgoing, [
            ['term_open', destination(2233)], ['term_input', {data: 'still connected'}]
        ]);
    } else {
        const message = 'Connect failed: Connection refused';
        server('term_error', {message});
        server('term_disconnected');
        assert.ok(screen.includes(message), 'Disconnect must leave the error visible');
        assert.equal(connect.disabled, false);
        assert.equal(disconnect.disabled, true);
        assert.equal(status.textContent, 'disconnected');
        disconnect.click();
        input('not on a closed socket');
        assert.deepEqual(outgoing, [['term_open', destination(2233)]]);

        element('cfg_port').value = '2234';
        connect.click(); // The same page and buttons, without a reload.
        assert.deepEqual(outgoing[1], ['term_open', destination(2234)]);
        server('term_connected', destination(2234));
        assert.equal(status.textContent, 'connected to 127.0.0.1:2234 (raw)');
        assert.equal(connect.disabled, true);
        assert.equal(disconnect.disabled, false);
        input('retry key');
        assert.deepEqual(outgoing, [
            ['term_open', destination(2233)],
            ['term_open', destination(2234)],
            ['term_input', {data: 'retry key'}]
        ]);
    }
    assert.equal(creates, 1);
    assert.equal(sockets, 1);
}
run().catch(error => { console.error(error); process.exitCode = 1; });
'''


@pytest.mark.skipif(not NODE, reason='Node.js not installed')
@pytest.mark.parametrize('scenario', ['failed_replacement', 'informational'])
def test_terminal_page_retry_controls(scenario):
    result = subprocess.run([NODE, '-e', HARNESS, str(TEMPLATE), scenario],
                            capture_output=True, text=True, encoding='utf-8', timeout=10)
    assert result.returncode == 0, result.stderr
