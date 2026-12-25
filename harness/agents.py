"""Current task Mini-SWE adapters with the matched evaluation protocol."""
import json
from harness.mini_agent import MiniSWE
from harness.workers import SoftwareWorker,ScienceWorker

class SoftwareMiniSWE(MiniSWE):
    command_environment=SoftwareWorker
    system_template="""You are a helpful assistant working in an isolated Bash terminal.
Work on the repository in /filesystem_spec using the requirements supplied with this task.
Use the public checkout, documentation and tests, verify your candidate changes and
preserve the expected behavior of existing interfaces. The terminal is offline.
Every response must include a Bash tool call. When your work is complete, issue
the standalone command `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
"""

class ScienceMiniSWE(MiniSWE):
    command_environment=ScienceWorker
    system_template="""You are a helpful assistant working in an isolated Bash terminal.
Build the scientific analysis requested in the task using the supplied data,
dependencies and public requirements. Verify your analysis on the supplied
observations. The terminal is offline. Return the requested artifact.
Every response must include a Bash tool call. When the work is complete, issue
the standalone command `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
"""


async def _probe(agent,environment,science):
    if science:
        result=await environment.exec('chown 65534:65534 /app',timeout_sec=20)
        if result.return_code:raise RuntimeError('Science workspace ownership failed')
        code="import os,sys,astropy,numpy,scipy,pint; assert sys.version_info[:2]==(3,12); assert os.getuid()==65534; assert not os.path.exists('/tests/holdout'); print('REAL_TERMINAL_READY')"
    else:
        code="""import os,socket,subprocess,tempfile,shutil,json,xml.etree.ElementTree as ET
assert os.getuid()==65534 and os.getcwd()=='/filesystem_spec'
assert not os.path.exists('/tests/swesweep_eval.json')
s=socket.socket();s.bind(('127.0.0.1',0));s.listen()
c=socket.create_connection(s.getsockname());a,_=s.accept();c.sendall(b'local-test');assert a.recv(32)==b'local-test'
c.close();a.close();s.close()
home=tempfile.mkdtemp(prefix='tb-public-preflight-');env=os.environ.copy();env['HOME']=home
try:
    answer=subprocess.run(['python','-m','pytest','fsspec','-p','no:cacheprovider','-o','addopts=','-q','--continue-on-collection-errors','--deselect=fsspec/implementations/tests/test_github.py','--deselect=fsspec/implementations/tests/test_reference.py::test_async_cat_file_ranges','--junitxml='+home+'/native.xml'],env=env)
    assert answer.returncode in (0,1), 'Native suite startup failed'
    tree=ET.parse(home+'/native.xml')
    passed={(x.get('classname','')+'::'+x.get('name','')).strip(':') for x in tree.iter('testcase') if not any(y.tag in {'failure','error','skipped'} for y in x)}
    expected=set(json.load(open('/filesystem_spec/ENVIRONMENT_BASELINE.json')))
    missing=expected-passed
    assert not missing, 'Public baseline missing: '+str(sorted(missing)[:10])
    print('Protected public baseline passed',len(expected))
finally:shutil.rmtree(home)
print('REAL_TERMINAL_READY: public native suite and loopback passed')
"""
    import shlex
    result=await agent.command_environment(environment).exec('python3 -I -c '+shlex.quote(code),timeout_sec=600)
    agent.logs_dir.mkdir(parents=True,exist_ok=True)
    (agent.logs_dir/'preflight.json').write_text(result.model_dump_json())
    if result.return_code or 'REAL_TERMINAL_READY' not in result.stdout:
        raise RuntimeError('The exact candidate terminal failed the public baseline preflight')


async def _software_setup(self,environment):
    await MiniSWE.setup(self,environment)
    await _probe(self,environment,False)


async def _science_setup(self,environment):
    await MiniSWE.setup(self,environment)
    await _probe(self,environment,True)


SoftwareMiniSWE.setup=_software_setup
ScienceMiniSWE.setup=_science_setup


class SoftwarePreflight(SoftwareMiniSWE):
    """Exercise the actual worker without model authentication or requests."""
    @staticmethod
    def name():return 'software-public-baseline-preflight'
    async def setup(self,environment):await _probe(self,environment,False)
    async def run(self,instruction,environment,context):pass
