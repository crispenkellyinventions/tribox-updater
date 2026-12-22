"""Tribox H5 initial setup. Runs as a local appliance service."""
import errno, hashlib, json, logging, os, secrets, select, shutil, subprocess, termios, time
from html import escape
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Queue,Empty
from threading import Thread,Lock
from urllib.request import urlopen
from http.client import HTTPException
from qrcodegen import QrCode

STATE=Path('/var/lib/tribox-firstboot')
ROOT=Path(__file__).resolve().parent
PENDING=Path('/run/tribox-pending')
VERSION='0.5.0'
URL='https://raw.githubusercontent.com/crispenkellyinventions/tribox-updater/5e96c39dc8322c3de13bde7f0bbdc6d8107c85f5/Tribox_TV_Update_0.5.0.deb'
SIZE=924060
DIGEST='8a66832cd135bdfaed9f57f684aba4326c8f8e5099f63538dab6b68616c4106e'
PORT=8080
APT=['apt-get','-o','DPkg::Lock::Timeout=120','-o','Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources','-o','Dir::Etc::sourceparts=-','-o','Acquire::Retries=3','-o','Acquire::https::Timeout=30']

def run(*args,timeout=30):
  return subprocess.run(args,capture_output=True,text=True,errors="replace",timeout=timeout,check=True).stdout.strip()

def address():
  for link in json.loads(run('ip','-j','-4','address','show','up')):
    if not (Path('/sys/class/net')/link['ifname']/'device').exists():continue
    for a in link.get('addr_info',[]):
      if a['scope']=='global' and not a['local'].startswith('169.254.'):
        return a['local']
  return None

def tv(message,url=None):
  lines=['\033[0m\033[2J\033[H\033[1;36m   T R I B O X   \033[0m  /  SETUP','',message]
  if url:
    lines.extend(['',url])
    qr=QrCode.encode_text(url,QrCode.Ecc.LOW)
    w=qr.get_size()+8
    cols,rows=shutil.get_terminal_size((80,45))
    if cols>=w+1 and rows>=w//2+9 and (rows<w+8 or cols<2*w):
      for y in range(-4,w-4,2):
        lines.append('\033[30;107m'+''.join((' ','▀','▄','█')[int(qr.get_module(x,y))+2*int(qr.get_module(x,y+1))] for x in range(-4,w-4))+'\033[0m')
    elif cols>=2*w and rows>=w+8:
      for y in range(-4,w-4):
        lines.append(''.join(('\033[40m' if qr.get_module(x,y) else '\033[107m')+'  ' for x in range(-4,w-4))+'\033[0m')
  print('\n'.join(lines),flush=True)

def keyboard():
  try:
    with open('/dev/tty1','r') as tty:
      if select.select([tty],[],[],0)[0]:return tty.readline().strip().lower()
  except OSError:pass
  return None

def wifi():
  dev=next((p.name for p in Path('/sys/class/net').iterdir() if (p/'phy80211').exists() or (p/'wireless').exists()),None)
  if not dev:raise RuntimeError('No Wi-Fi adapter detected. Connect the adapter and try again.')
  tv('Wi-Fi  /  WPA2 Personal\nEnter your network name or press Enter to go back.')
  with open('/dev/tty1','r') as t:
    name=t.readline().rstrip('\n').encode()
    if not name:return
    print('Password (hidden)',flush=True)
    old=termios.tcgetattr(t)
    flags=termios.tcgetattr(t)
    flags[3]&=~termios.ECHO
    try:
      termios.tcsetattr(t,termios.TCSANOW,flags)
      password=t.readline().rstrip('\n').encode()
    finally:termios.tcsetattr(t,termios.TCSANOW,old)
  if not (1<=len(name)<=32 and 8<=len(password)<=63):raise RuntimeError('Check the network name and WPA2 password.')
  psk=hashlib.pbkdf2_hmac('sha1',password,name,4096,32).hex()
  tv('Joining Wi-Fi…')
  keyfile=Path('/etc/NetworkManager/system-connections/Tribox.nmconnection')
  keyfile.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
  keyfile.write_text('[connection]\nid=Tribox\ntype=wifi\nautoconnect=true\n[wifi]\nmode=infrastructure\nssid='+';'.join(map(str,name))+';\n[wifi-security]\nkey-mgmt=wpa-psk\npsk='+psk+'\n[ipv4]\nmethod=auto\n[ipv6]\nmethod=auto\n')
  keyfile.chmod(0o600)
  if shutil.which('nmcli') and subprocess.run(['systemctl','is-active','--quiet','NetworkManager']).returncode==0:
    run('nmcli','connection','reload')
    run('nmcli','--wait','35','connection','up','Tribox',timeout=42)
    return
  config=Path('/run/tribox-wpa.conf')
  config.write_text('network={\n ssid='+name.hex()+'\n scan_ssid=1\n key_mgmt=WPA-PSK\n psk='+psk+'\n}\n')
  Path('/run/systemd/network').mkdir(exist_ok=True,parents=True)
  Path('/run/systemd/network/01-tribox.network').write_text('[Match]\nName='+dev+'\n[Network]\nDHCP=ipv4\n')
  run('networkctl','reload')
  subprocess.run(['systemctl','stop','tribox-wifi.service'],capture_output=True)
  run('ip','link','set',dev,'up')
  run('systemd-run','--collect','--unit=tribox-wifi','/usr/sbin/wpa_supplicant','-i',dev,'-c',str(config))
  for _ in range(35):
    if address():return
    time.sleep(1)
  raise RuntimeError('No network address. Check the Wi-Fi name and password.')

def valid(b):
  return len(b)==SIZE and hashlib.sha256(b).hexdigest()==DIGEST

def fetch(update):
  target=STATE/'tribox-tv.deb'
  if target.exists() and valid(target.read_bytes()):return target
  for attempt in range(4):
    update('Downloading Tribox '+VERSION+'  ·  attempt '+str(attempt+1)+' of 4')
    try:
      with urlopen(URL,timeout=45) as response:
        b=response.read(SIZE+1)
        if not response.geturl().startswith('https://') or not valid(b):
          raise RuntimeError('Firmware verification failed. Nothing was installed.')
      tmp=target.with_suffix('.part')
      tmp.write_bytes(b)
      tmp.replace(target)
      return target
    except (OSError,HTTPException):
      if attempt==3:raise RuntimeError('Could not reach the firmware server. Check internet access and retry.')
      time.sleep(4*2**attempt)

import re
from urllib.parse import parse_qs

def networks():
  dev=next((p.name for p in Path('/sys/class/net').iterdir() if (p/'phy80211').exists() or (p/'wireless').exists()),None)
  if not dev:return [],'No Wi-Fi adapter detected. Connect it and refresh, or keep Ethernet.'
  try:
    run('ip','link','set',dev,'up')
    text=run('iw','dev',dev,'scan',timeout=10)
    names=sorted({s for s in re.findall(r'(?m)^\s*SSID: (.+)$',text) if s.isprintable() and len(s.encode())<=32})
    return names,'Choose your network or enter its name below.'
  except (OSError,ValueError,subprocess.SubprocessError):
    return [],'Enter your network name or refresh to scan again.'

def form():
  names,hint=networks()
  options=''.join('<option>'+escape(x)+'</option>' for x in names)
  return f"""<form method="post">
<label>Full name<input name="name" autocomplete="name" maxlength="100" required></label>
<label>Email<input name="email" type="email" maxlength="254" autocomplete="email" required></label>
<label>Four-digit device passcode<input name="pin" type="password" inputmode="numeric" pattern="[0-9]{{4}}" maxlength="4" autocomplete="new-password" required></label>
<h2>Wi-Fi</h2><p>{escape(hint)}</p>
<label>Network<select name="network"><option value="">Keep current connection</option>{options}</select></label>
<label>Other or hidden network<input name="ssid" maxlength="32" autocomplete="off"></label>
<label>Wi-Fi password<input name="password" type="password" autocomplete="new-password" maxlength="64"></label>
<p>Use a trusted home network. Setup uses local HTTP. Your profile stays on this box.</p>
<a href="">Refresh networks</a>
<button>Install Tribox</button></form>"""

def parse(body):
  fields=parse_qs(body.decode(),keep_blank_values=True,strict_parsing=True,max_num_fields=6,errors='strict')
  if any(len(v)!=1 or not all(c.isprintable() for c in v[0]) for v in fields.values()):raise ValueError
  name,email,pin,network,ssid,password=[fields[k][0] for k in ('name','email','pin','network','ssid','password')]
  if not name.strip() or len(name)>100 or len(email)>254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',email) or not re.fullmatch('[0-9]{4}',pin):raise ValueError
  selected=ssid or network
  if len(selected.encode())>32 or (password and (not selected or not (8<=len(password.encode())<=63 or re.fullmatch('[a-fA-F0-9]{64}',password)))):raise ValueError
  return name.strip(),email,pin,selected,password,bool(ssid)

def configure(fields,update):
  name,email,pin,ssid,password,hidden=fields
  if ssid:
    update('Connecting to Wi-Fi. Keep Ethernet connected.')
    command=['nmcli','--wait','45','device','wifi','connect',ssid]
    if password:command+=['password',password]
    if hidden:command+=['hidden','yes']
    try:
      run('nmcli','radio','wifi','on')
      run(*command,timeout=52)
    except (OSError,subprocess.SubprocessError):
      raise RuntimeError('Wi-Fi connection failed. Check the password or keep Ethernet.') from None
  update('Saving local profile')
  salt=secrets.token_bytes(16)
  record=dict(name=name,email=email,network=ssid or None,passcode=dict(algorithm='pbkdf2-sha256',iterations=600000,salt=salt.hex(),hash=hashlib.pbkdf2_hmac('sha256',pin.encode(),salt,600000).hex()))
  script="""import os,sys,tempfile,pathlib
p=pathlib.Path.home()/'.local/share/tribox-tv'
p.mkdir(mode=0o700,parents=True,exist_ok=True)
with tempfile.NamedTemporaryFile(dir=p,delete=False) as f:
 f.write(sys.stdin.buffer.read())
 f.flush()
 os.fsync(f.fileno())
os.replace(f.name,p/'owner.json')"""
  subprocess.run(['runuser','-u','tribox-tv','--','python3','-I','-c',script],input=json.dumps(record).encode(),check=True,timeout=15)

def installed():
  p=subprocess.run(['dpkg-query','-W','-f=${Status} ${Version}','tribox-tv-update'],capture_output=True,text=True)
  return p.returncode==0 and p.stdout.startswith('install ok installed ') and subprocess.run(['dpkg','--compare-versions',p.stdout.strip().split()[-1],'ge',VERSION]).returncode==0 and (STATE/'packages-ok').is_file()

def activate(unit,update):
  update('Enabling '+unit)
  run('systemctl','enable',unit,timeout=100)
  update('Starting '+unit)
  run('systemctl','start','--no-block',unit,timeout=90)
  for _ in range(90):
    if subprocess.run(['systemctl','is-active','--quiet',unit]).returncode==0:return
    if subprocess.run(['systemctl','is-failed','--quiet',unit]).returncode==0:break
    time.sleep(1)
  raise RuntimeError(unit+' did not start. Completed installation steps are saved.')

def failure(e,stage):
  if isinstance(e,RuntimeError):return str(e)
  code='timeout' if isinstance(e,subprocess.TimeoutExpired) else ('exit '+str(e.returncode) if isinstance(e,subprocess.CalledProcessError) else 'OS '+str(e.errno) if isinstance(e,OSError) else type(e).__name__)
  return stage+' failed ('+code+'). Retry resumes after completed packages.'

def provision(update,fields=None):
  update('Checking installed packages')
  if not installed():
    if shutil.disk_usage('/').free<3*1024**3:
      raise RuntimeError('Less than 3 GB free. Restart once to finish expanding the card or use a larger card.')
    package=fetch(update)
    update('Preparing system software. Keep power and internet connected.')
    env=dict(os.environ,DEBIAN_FRONTEND='noninteractive',NEEDRESTART_MODE='l')
    with (STATE/'install.log').open('ab') as log:
      for cmd,msg in [(['-o','APT::Update::Error-Mode=any','update'],'Refreshing software sources'),
              (['install','-y','--no-install-recommends','pipewire-audio','network-manager','polkitd',str(package)],'Installing the TV interface, audio and updater')]:
        update(msg+'. Keep the box powered on.')
        result=subprocess.run(APT+cmd,env=env,stdout=log,stderr=log,timeout=3600,umask=0o022)
        if result.returncode:
          raise RuntimeError(msg+' failed. Check your connection and retry. Details are in install.log.')
    if run('dpkg-query','-W','-f=${Status} ${Version}','tribox-tv-update')!='install ok installed '+VERSION:
      raise RuntimeError('The installed Tribox version did not pass verification.')
    (STATE/'packages-ok').touch()
  update('Reloading system services')
  run('systemctl','daemon-reload',timeout=120)
  activate('NetworkManager.service',update)
  if Path('/run/tribox-wpa.conf').exists():
    update('Saving Wi-Fi settings. The phone may briefly disconnect.')
    subprocess.run(['systemctl','stop','tribox-wifi.service'],capture_output=True)
    Path('/run/systemd/network/01-tribox.network').unlink(missing_ok=True)
    update('Reloading Wi-Fi configuration')
    run('networkctl','reload')
    run('nmcli','connection','reload')
    update('Switching to saved Wi-Fi')
    run('nmcli','--wait','45','connection','up','Tribox',timeout=55)
    Path('/run/tribox-wpa.conf').unlink(missing_ok=True)
  if fields:configure(fields,update)
  update('Checking the automatic updater.')
  if not os.access('/usr/bin/tribox-update',os.X_OK) or not Path('/etc/tribox-tv/updater.ini').is_file():
    raise RuntimeError('Updater files are missing. Retry installation.')
  update('Enabling Tribox TV')
  run('systemctl','enable','tribox-tv.service',timeout=100)
  activate('tribox-update.timer',update)
  update('Verifying updater timer')
  run('systemctl','is-enabled','tribox-update.timer')
  update('Saving setup completion marker')
  run('runuser','-u','tribox-tv','--','touch','/var/lib/tribox-tv/image-setup-complete')
  update('Opening your home screen…')
  PENDING.touch()
  try:
    subprocess.run(["systemctl","reset-failed","tribox-tv.service"],capture_output=True)
    run('systemctl','start','tribox-tv.service',timeout=105)
    run('/usr/lib/tribox-tv/wait-home',timeout=85)
    run('systemctl','is-active','tribox-tv.service')
    if not Path('/run/tribox-tv/visible').exists():raise RuntimeError('Home screen did not open.')
    (STATE/'complete').touch()
    os.sync()
  except Exception:
    subprocess.run(['systemctl','stop','tribox-tv.service'],capture_output=True)
    subprocess.run(['chvt','1'],capture_output=True)
    raise RuntimeError('Home screen failed to open. Setup is still available. Retry or restart the box.')
  finally:PENDING.unlink(missing_ok=True)

class SetupHandler(BaseHTTPRequestHandler):
  def log_message(self,*args):pass
  def setup(self):
    super().setup()
    self.connection.settimeout(6)
  def paired(self):
    if self.headers.get('Host')==self.server.host and compare_digest(self.path.encode(),self.server.route.encode()):return True
    self.send_error(404)
    return False
  def do_GET(self):
    if not self.paired():return
    busy=self.server.busy
    heading='Installing Tribox' if busy else 'Set up your TV'
    action='<meta http-equiv="refresh" content="6">' if busy else form()
    doc=f"""<!doctype html><html lang="en"><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Tribox</title><style>
body{{background:radial-gradient(ellipse at top,#173541,transparent 55%),#05080c;color:#fff0d5;margin:0 auto;max-width:28rem;min-height:100vh;padding:5vh 7vw 0;font:18px/1.55 system-ui}}
header{{color:#84ecf0;font-weight:600;letter-spacing:.35em;font-size:14px}}h1{{font-size:2.35rem;letter-spacing:-.04em;margin:2rem 0 1rem}}
p{{color:#d2dee4}}button{{background:#6fe3e9;border:none;color:#052029;padding:1rem;width:100%;font:bold 1.1rem system-ui;border-radius:1rem;margin:1.4rem 0}}
input,select{{display:block;width:100%;box-sizing:border-box;background:#102230;color:#fff;border:1px solid #44778b;border-radius:12px;padding:13px;margin:5px 0 16px;font-size:17px}}a{{color:#84ecf0}}p{{font-size:16px}}footer{{border-top:1px solid #31414d;padding-top:1rem;color:#afbdc6;font-size:.92rem}}</style>
<header>TRIBOX</header><h1>{heading}</h1><p>{escape(self.server.status)}</p>{action}
<footer>Keep the power connected. When Home appears, scan the new code on the TV to use your phone as a remote.</footer></html>""".encode()
    self.send_response(200)
    self.send_header('Content-Type','text/html; charset=utf-8')
    self.send_header('Cache-Control','no-store')
    self.send_header('Referrer-Policy','same-origin')
    self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
    self.send_header('Content-Length',str(len(doc)))
    self.end_headers()
    self.wfile.write(doc)
  def do_POST(self):
    if not self.paired():return
    if self.headers.get('Origin') not in (None,'http://'+self.server.host):
      self.send_error(403)
      return
    try:
      length=int(self.headers.get('Content-Length','0'))
      if not 0<length<=4096:raise ValueError
      fields=parse(self.rfile.read(length))
    except (ValueError,KeyError):
      self.send_error(400,'Check your name, email, four-digit PIN and Wi-Fi password. Go back to retry.')
      return
    submit(self.server,fields)
    self.send_response(303)
    self.send_header('Location',self.server.route)
    self.end_headers()

def submit(s,fields=None):
  with s.lock:
    if not s.busy:
      s.busy=True
      s.status='Starting installation…'
      s.queue.put_nowait(fields)

def main():
  (ROOT/'tribox-tv.deb').unlink(missing_ok=True)
  for p in Path('/var/lib/apt/lists').glob('*_*'):
    if p.is_file() and p.name.endswith(('_Packages','_InRelease')):
      with p.open('rb') as inp:
        if inp.read(1)==bytes(1):p.unlink()
  subprocess.run(['chvt','1'],check=False)
  while True:
    ip=address()
    if not ip:
      tv('Connect Ethernet to your router.\nFor Wi-Fi, type W and press Enter on a USB keyboard.')
      while not ip:
        if keyboard()=='w':
          try:wifi()
          except (OSError,subprocess.SubprocessError,RuntimeError) as e:
            tv((str(e) if isinstance(e,RuntimeError) else 'Could not join Wi-Fi.')+'\nType W and press Enter to retry, or connect Ethernet.')
        time.sleep(2)
        ip=address()
    with ThreadingHTTPServer((ip,PORT),SetupHandler) as s:
      s.host=f'{ip}:{PORT}'
      s.route='/'+secrets.token_urlsafe(12)
      url='http://'+s.host+s.route
      s.queue=Queue(1)
      s.busy=False
      s.lock=Lock()
      s.status='Create your local Tribox profile and choose a connection.'
      Thread(target=s.serve_forever,daemon=True).start()
      tv('Scan to set up your profile and Wi-Fi. Enter skips the profile.',url)
      resume=Path('/run/tribox-resume-home')
      if resume.exists():
        resume.unlink()
        if installed() and Path('/var/lib/tribox-tv/image-setup-complete').exists():submit(s)
      def update(message):
        s.status=message
        tv(message)
      try:
        while True:
          if keyboard()=='':submit(s)
          try:fields=s.queue.get(timeout=1)
          except Empty:
            if address()!=ip:break
            continue
          try:
            provision(update,fields)
            return
          except (RuntimeError,OSError,subprocess.SubprocessError) as e:
            error=failure(e,s.status)
            logging.error('%s',error)
            with s.lock:
              s.status=error
              tv(s.status+'\nPress Enter or scan to retry.',url)
              s.busy=False
      finally:s.shutdown()

if __name__=='__main__':main()

