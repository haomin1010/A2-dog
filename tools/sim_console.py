"""Offline console integration checks. Only local mock TCP/HTTP endpoints."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from aiohttp.test_utils import TestClient, TestServer
from body.server import BodyServer
from body.display import DisplaySignals
from body.robot import MockRobot
from body.skills import Skills
from body.nav import MockNav
from body.topology import TopologyPlaces
from brain.dashboard import Dashboard
from brain.body_client import BodyClient
from brain.panel import Panel


async def test(data, browser=False):
    os.environ["A2_PAUSE_TRIAL"]="1"
    places=TopologyPlaces(data)
    robot=MockRobot()
    nav=MockNav(localize_delay=0)
    nav.display=DisplaySignals()
    robot.stand_up()
    robot.display_speed=.17
    nav.localize_at(places.map,places.find('1号点')[1])
    nav.ws_ok["mock"]=True
    body=BodyServer(robot,Skills(robot,nav=nav,places=places))
    server=await asyncio.start_server(body.handle,'127.0.0.1',0)
    client=BodyClient("127.0.0.1",server.sockets[0].getsockname()[1])
    client.want_display=True
    dash=Dashboard()
    dash.panel=Panel(client,SimpleNamespace(running=False),None,SimpleNamespace(blocked=lambda:False))
    queue=[]
    def received(text):
        queue.append(text)
        dash.emit("heard",text)
    dash.on_command=received
    dash.emit('info','模拟机联调')
    dash.listening=True
    dash.wake_words=['阿波罗']
    nav.display.ingest(dict(type="robot_data",data=dict(batteryPower=69,batteryPowerSecondary=65)),time.monotonic())
    nav.display.ingest(dict(type="collision",errorCode=423),time.monotonic())
    try:
        await client.connect()
        await asyncio.sleep(.38)
        dash.panel.sync(dash)
        if browser:
            await dash.start("127.0.0.1",18095)
            print('MOCK READY',flush=True)
            await asyncio.sleep(75)
            return
        async with TestClient(TestServer(dash.app(),host='127.0.0.1')) as http:
            async def get(url):
                r=await http.get(url)
                assert r.status==200,(url,r.status)
                return await r.json()
            s=await get('/api/state')
            assert s['online'] and s['mock'] and s['layout_id']
            assert s['body']['nav']['pose']['x']==1.5 and s['body']['nav']['localized']
            assert s['signals']['battery']==[69,65] and s['signals']['speed']==.17
            assert s['events'][-1]['where']['layout_id']==s['layout_id']
            assert s['events'][-1]['where']['run']==s['navigation_run']==0
            assert s['voice']['stage']=='off'
            dash.panel.executor.navigation_run=1
            dash.panel.window=SimpleNamespace(until=time.monotonic()+12)
            dash.panel.recorder=SimpleNamespace(stage='capturing',meter=(time.monotonic(),900),
                                                in_motion=lambda:True)
            s=await get('/api/state')
            assert s['navigation_run']==1 and s['events'][-1]['where']['run']==0
            assert s['voice']==dict(stage='capturing',guard=None,awake=True,quick=True,
                                    local=False,query_seconds=0)
            from brain.local_voice import QueryWindow
            dash.panel.recorder.local=True
            dash.panel.window=QueryWindow(enabled=True)
            dash.panel.window.replied(0, SimpleNamespace(remaining=lambda:0))
            voice=(await get('/api/state'))['voice']
            assert voice['local'] and voice['awake'] and 0 < voice['query_seconds'] <= 10
            dash.panel.window.disarm()
            assert not (await get('/api/state'))['voice']['awake']
            dash.panel.recorder.meter=(0,0)
            assert dash.panel.read()['voice']['stage']=='waiting'
            dash.panel.recorder.stage='transcribing'
            dash.panel.guard=SimpleNamespace(blocked=lambda:True,remaining=lambda:2,tail_s=1.5)
            assert dash.panel.read()['voice']['guard']=='speaking'
            dash.panel.guard.remaining=lambda:.8
            assert dash.panel.read()['voice']['guard']=='tail'
            assert dash.panel.read()['voice']['stage']=='transcribing'
            dash.panel.guard.blocked=lambda:False
            assert not (await get('/api/state?since=2'))['events']
            assert (await get('/api/state?since=99&session=old'))['events']
            meta=await get('/api/map?id='+s['layout_id'])
            assert meta["topology"]=="indoor-test" and meta['map']=='demo-map'
            assert len(meta['nodes'])==3 and len(meta['edges'])==2 and meta['version']==7
            assert (await http.get('/api/map?id=wrong')).status==409
            assert (await http.get('/ui/simulation.js')).status==404
            assert (await http.get('/ui/console.js')).status==200
            assert (await http.get('/')).status==200
            assert (await http.post('/api/cmd',json={'text':'x'},headers={'Origin':'https://invalid.example'})).status==403
            assert (await http.post('/api/cmd',json={'text':'x','layout_id':'wrong'})).status==409
            assert (await http.post('/api/cmd',json={'text':'x'},headers={'X-A2-Session':'other'})).status==409
            assert not queue
            assert (await http.post('/api/cmd',json={'text':'任务进度'})).status==200
            assert queue==['任务进度']
            nav_state=client.state['nav']
            nav_state["localization_map"]="another-map"
            assert not dash.panel.read()["body"]["nav"]["localized"]
            assert dash.panel.read()["body"]["nav"]["pose"] is None
            nav_state["localization_map"]="demo-map"
            last=client.pong_at
            client.pong_at-=2
            stale=dash.panel.read()
            assert client.connected and not stale["online"] and not stale["layout_id"]
            assert stale["body"]["nav"]["pose"] is None and not stale["signals"]
            client.pong_at=last
            client.display['layout_id']='stale'
            assert not (await get('/api/state'))['layout_id']
            await client.close()
            disconnected=await get('/api/state')
            assert not disconnected['online'] and disconnected['body']['nav']['pose'] is None
            assert (await http.post('/api/cmd',json={'text':'x'})).status==409
            assert len(queue)==1
            print('PASS: optional handshake, independent map, pose, metrics, risk, events, stale state, origin and command guard')
        dash.replay={'layout':meta}
        async with TestClient(TestServer(dash.app(),host='127.0.0.1')) as http:
            for path in ('/api/cmd','/api/look'):
                assert (await http.post(path,json={'text':'x'})).status==403
            assert len(queue)==1
        test_plan()
        print('PASS: replay rejects POST, planning data bounded, no stale or mismatched path')
    finally:
        await client.close()
        server.close()
        await server.wait_closed()
        robot.close()


async def test_video():
    import numpy as np
    from brain.video import VideoSource
    video=VideoSource.__new__(VideoSource)
    import threading
    video._lock=threading.Lock()
    video._frame=np.zeros((270,480,3),dtype=np.uint8)
    video._frame_seq=1
    video._frame_t=time.monotonic()
    dash=Dashboard(video)
    dash.show_boxes([{'box':[.2,.3,.4,.5],'label':'test'}])
    async with TestClient(TestServer(dash.app(),host='127.0.0.1')) as http:
        pic=await http.get('/snap.jpg')
        assert pic.status==200 and (await pic.read()).startswith(b'\xff\xd8')
        stream=await http.get('/stream')
        head=await asyncio.wait_for(stream.content.readuntil(b'\r\n\r\n'),2)
        assert b'Content-Type: image/jpeg' in head
        assert await stream.content.readexactly(2)==b'\xff\xd8'
        stream.close()
        video._frame_t-=5
        assert (await http.get('/snap.jpg')).status==503
        print("PASS synthetic JPEG, MJPEG with overlay, stale-frame rejection")


def test_plan():
    stream=DisplaySignals()
    leg=SimpleNamespace(phase='running',target={'x':3,'y':0})
    state={'nav':{'localized':True}}
    skills=SimpleNamespace(leg=leg)
    def read():
        return stream.snapshot(skills,state).get('plan')
    msg={'type':'realtime_trajectory','data':{'trajectory':[{'x':x*.01,'y':0} for x in range(301)]}}
    stream.ingest(msg,time.monotonic())
    assert len(read())==96 and read()[-1]==[3,0]
    leg.phase='paused'
    assert not read()
    leg.phase='running'
    leg.target['x']=9
    assert not read()
    leg.target['x']=3
    stream.ingest(msg,time.monotonic()-4)
    assert not read()
    stream.ingest({'type':'realtime_trajectory','data':{'trajectory':[{},{}]}},time.monotonic())
    assert not read()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--browser',action='store_true')
    parser.add_argument('--video-test',action='store_true',help='Synthetic OpenCV frames only')
    args=parser.parse_args()
    if args.video_test:
        asyncio.run(test_video())
    with tempfile.TemporaryDirectory() as tmp:
        file=Path(tmp)/'indoor-test'/'data.json'
        file.parent.mkdir()
        file.write_text(json.dumps(dict(version=7,pcds=['demo-map'],
            vertices={str(i):dict(pcd='demo-map',pos=[i*1.5,i%2,0],rpy=[0,0,0]) for i in range(1,4)},
            edges={'a':{'v':[1,2]},'b':{'v':[2,3]}})), encoding='utf-8')
        asyncio.run(test(file,args.browser))
