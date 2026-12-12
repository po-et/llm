"""Check simonw/llm#1205 in an isolated controlling terminal and mock Chat Completions."""
import fcntl, json, os, pty, signal, subprocess, sys, tempfile, termios, threading, time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer

class Chat(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path != '/v1/chat/completions' or data['model'] != 'gpt-4o' or not data['stream'] or data['messages'][-1]['content'] != 'hi':
            self.send_error(400)
            return
        self.server.calls += 1
        chunks = []
        for delta, reason in [({'role': 'assistant', 'content': 'terminal-check'}, None), ({}, 'stop')]:
            chunks.append("data: " + json.dumps({'id':'chatcmpl-test','model':'gpt-4o','object':'chat.completion.chunk','created':1,
                         'choices':[{'index':0,'delta':delta,'finish_reason':reason}]}) + "\n\n")
        body = (''.join(chunks) + 'data: [DONE]\n\n').encode()
        self.send_response(200)
        self.send_header('Content-Type','text/event-stream')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

def session():
    fcntl.ioctl(0,termios.TIOCSCTTY,0)
    os.tcsetpgrp(0,os.getpgrp())
    assert os.isatty(0) and os.tcgetpgrp(0)==os.getpgrp()
    assert termios.tcgetattr(0)[3] & termios.TOSTOP == 0
    home = Path(os.environ['HOME'])
    def execute(name, argv, bg=True):
        dest = home / (name+'.txt')
        with dest.open('wb') as out:
            proc = subprocess.Popen(argv, stdout=out, process_group=0 if bg else -1)
            end=time.monotonic()+25
            while True:
                pid, status=os.waitpid(proc.pid,os.WNOHANG|os.WUNTRACED)
                if pid and os.WIFSTOPPED(status):
                    result=signal.Signals(os.WSTOPSIG(status)).name
                    proc.terminate()
                    os.kill(proc.pid, signal.SIGCONT)
                    proc.wait(timeout=5)
                    break
                if pid:
                    proc.returncode = os.waitstatus_to_exitcode(status)
                    result=proc.returncode
                    break
                if time.monotonic()>=end:
                    proc.terminate()
                    proc.wait(timeout=5)
                    result='timeout'
                    break
                time.sleep(0.03)
        return [result,dest.read_text()[:200]]
    py = sys.executable
    prompt = ['llm','-m','gpt-4o','hi']
    results = {
        'positive_tcsetattr': execute('tto',[py,'-c','import termios; termios.tcsetattr(0,termios.TCSANOW,termios.tcgetattr(0))']),
        'positive_read': execute('tti',[py,'-c','import os; os.read(0,1)']),
        'readline': execute('rl',[py,'-c','import readline; print(readline.__doc__)']),
        'version': execute('ver',['llm','--version']),
        'foreground':execute('fg',prompt,False),
        'background':execute('bg',prompt)
    }
    (home/'result.json').write_text(json.dumps(results))

if len(sys.argv)>1:
    session()
else:
    home = Path(tempfile.mkdtemp(dir=os.environ['RUNNER_TEMP']))
    with HTTPServer(('127.0.0.1',0),Chat) as server:
        server.calls=0
        threading.Thread(target=server.serve_forever,daemon=True).start()
        env={'HOME':str(home),'LLM_USER_PATH':str(home),'PATH':os.environ['PATH'],'LLM_LOAD_PLUGINS':'',
             'TERM':'xterm-256color','INPUTRC':'/dev/null','NO_PROXY':'127.0.0.1','OPENAI_API_KEY':'fixture-only',
             'OPENAI_BASE_URL':f'http://127.0.0.1:{server.server_port}/v1'}
        master, slave = pty.openpty()
        job=subprocess.Popen([sys.executable,__file__,'session'],stdin=slave,stdout=slave,stderr=slave,
                             env=env,start_new_session=True)
        os.close(slave)
        buf=b''
        while True:
            try:
                data=os.read(master,1024)
            except OSError:
                break
            if not data:
                break
            buf+=data
        os.close(master)
        print("TTY",buf[-1500:])
        assert job.wait(timeout=5)==0
        report=json.loads((home/'result.json').read_text())
        print('Result',json.dumps(report),'requests',server.calls,flush=True)
        assert report['positive_tcsetattr'][0]=='SIGTTOU'
        assert report['positive_read'][0]=='SIGTTIN'
        assert report['foreground']==[0,'terminal-check\n']
        assert report['background']==report['foreground'] and server.calls==2,report
