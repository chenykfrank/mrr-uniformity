"""Explicitly confirmed signed I-V sweep, separate from low-bias ring scans."""
import argparse
import csv
import json
import math
import signal
import time
import tomllib
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from .cli import validate
from .drivers import K2450, TSL570, READ_SCPI, number, require
from .scan import snapshot, timestamp
from .drivers import connect

LIMIT = 0.01
STOP_A = 0.0098
TOL_V = 0.01

def voltage_grid(direction='positive'):
    require(direction in ('positive', 'negative'), '未知电压方向')
    if direction == 'negative':
        # Resolve the rising current observed near -0.5 V before larger steps.
        return [-i / 20 for i in range(11)] + [-i / 100 for i in range(51, 101)] + [-i / 20 for i in range(21, 151)]
    return [i / 10 for i in range(51)] + [5 + i / 20 for i in range(1, 51)]

def checked(reply, target):
    fields = reply.split(',')
    require(len(fields) == 3, '源表应答字段异常')
    current, voltage, flags = map(number, fields)
    require(flags in (136, 200), f'源状态异常或限流，状态 {flags}')
    require(abs(current) < STOP_A, f'电流达到停止线 {current} A')
    require(abs(voltage-target) <= TOL_V, f'实测电压偏差超过 10 mV，设定 {target} V，实测 {voltage} V')
    return current, voltage, int(flags)

def execute(config_path='lab.toml', direction='positive'):
    grid = voltage_grid(direction)
    folder = Path('data') / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + f'_ring01_{direction}_iv_live')
    folder.mkdir(parents=True)
    print('保存位置', folder.resolve(), flush=True)
    meta = dict(status='running', mode='live', started=timestamp(), min_V=min(grid), max_V=max(grid), requested_points=len(grid),
                limit_A=LIMIT, stop_A=STOP_A, tolerance_V=TOL_V, samples=3,
                measure_range_A=0.01, source_range_V=20, settle_s=0.3,
                direction=f'HI {direction} relative to LO', cleanup={})
    def save():
        (folder/'run.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2))
    save()
    try:
        config=tomllib.loads(Path(config_path).read_text())
        targets,local=validate(config,None)
        with ExitStack() as stack:
            trace=stack.enter_context((folder/'commands.log').open('x',buffering=1))
            def log(*parts): print(timestamp(),*parts,file=trace)
            l,s=[stack.enter_context(connect(t,local,config['timeout'],log)) for t in targets]
            laser,smu=TSL570(l),K2450(s)
            meta['instruments']=snapshot(laser,smu)
            require(not smu.tsp and not smu.on() and smu.error_count()==0,'需 SCPI、输出关闭、无未读错误')
            laser.ready()
            require(abs(laser.initial_nm-1310)<0.001 and abs(laser.power_dbm+5)<0.08 and abs(laser.monitor()+5)<1,'光源条件变化')
            print(json.dumps(meta['instruments'],ensure_ascii=False),flush=True)
            print(f'0 至 {grid[-1]} V，10 mA 限流，9.8 mA 中止。固定 10 mA 测量量程，逐次核对实测电压。',flush=True)
            require(input('输入 RUN 开始 > ').strip()=='RUN','取消')
            require(not smu.on() and smu.error_count()==0,'等待期间源表状态变化')
            csvout=stack.enter_context((folder/'iv_samples.csv').open('x',newline='',buffering=1))
            writer=csv.writer(csvout)
            writer.writerow(['utc','point','sample','set_V','read_V','current_A','source_status','duration_ms','valid','error'])
            # Output remains off throughout configuration. Cleanup begins before any settings change.
            try:
                for cmd in [':SOUR:FUNC VOLT', ':SENS:FUNC "CURR"', ':SENS:CURR:UNIT AMP',
                            ':SENS:COUN 1', ':SOUR:VOLT 0', ':SOUR:VOLT:RANG 20',
                            ':SOUR:VOLT:ILIM 0.01', ':SENS:CURR:RANG:AUTO OFF',
                            ':SENS:CURR:RANG 0.01', ':SENS:CURR:NPLC 1', ':SOUR:VOLT:READ:BACK ON']:
                    s.write(cmd)
                smu.verify_functions()
                smu.verify_bias(0,LIMIT)
                for cmd,want in [(':SOUR:VOLT:RANG?',20),(':SENS:CURR:RANG?',.01),(':SENS:CURR:RANG:AUTO?',0),(':SOUR:VOLT:READ:BACK?',1)]:
                    require(math.isclose(number(s.ask(cmd)),want,abs_tol=1e-10),'配置回读不符 '+cmd)
                require(smu.error_count()==0,'配置产生错误，保持输出关闭')
                smu.output(True)
                for point,v in enumerate(grid,1):
                    require(min(grid)<=v<=max(grid) and abs(v)<=7.5,'超出范围')
                    s.write(f':SOUR:VOLT {v:.4f}')
                    smu.verify_bias(v,LIMIT)
                    time.sleep(.3)
                    require(abs(laser.monitor()+5)<1,'光功率变化')
                    currents=[]
                    for j in range(1,4):
                        require(smu.on(),'输出已关闭')
                        start=time.monotonic()
                        reply=s.ask(READ_SCPI)
                        ms=(time.monotonic()-start)*1000
                        try:
                            cur,rv,flags=checked(reply,v)
                            require(not smu.flag(':SOUR:VOLT:ILIM:TRIP?',''),'源表限流')
                        except BaseException as exc:
                            fields=reply.split(',')
                            writer.writerow([timestamp(),point,j,v,fields[1] if len(fields)>1 else '',fields[0],fields[2] if len(fields)>2 else '',ms,0,str(exc)])
                            raise
                        writer.writerow([timestamp(),point,j,v,rv,cur,flags,ms,1,''])
                        currents.append(cur)
                    meta['completed_points']=point
                    print(f'{point}/{len(grid)}  {v:.2f} V  {sum(currents)/3*1e6:.5g} µA',flush=True)
                meta['status']='complete'
            finally:
                smu.output(False)
                s.write(':SOUR:VOLT 0')
                smu.verify_bias(0,LIMIT)
                meta['cleanup']['smu']='off_confirmed_zero_setpoint'
                meta['cleanup']['laser_nm']=laser.wavelength()
                meta['cleanup']['laser_monitor_dbm']=laser.monitor()
    except BaseException as exc:
        meta.update(status='aborted',error=f'{type(exc).__name__}: {exc}')
        raise
    finally:
        meta['ended']=timestamp()
        save()
    return folder

if __name__=='__main__':
    def interrupt(*_): raise KeyboardInterrupt
    for sig in (signal.SIGTERM,signal.SIGHUP): signal.signal(sig,interrupt)
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--live',action='store_true',required=True)
    p.add_argument('--config',default='lab.toml')
    p.add_argument('--direction', choices=['positive','negative'], default='positive')
    args=p.parse_args()
    execute(args.config,args.direction)
