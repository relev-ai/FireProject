"""IPv4 egress only. All network changes are confined to the runner container."""
import ipaddress
import os
import subprocess
import threading

DENIED = ('0.0.0.0/8','10.0.0.0/8','100.64.0.0/10','127.0.0.0/8','169.254.0.0/16',
          '172.16.0.0/12','192.0.0.0/24','192.0.2.0/24','192.88.99.0/24',
          '192.168.0.0/16','198.18.0.0/15','198.51.100.0/24','203.0.113.0/24',
          '224.0.0.0/4','240.0.0.0/4','168.63.129.16/32')

def policy(slots, dns, ports, extra):
    dns=ipaddress.IPv4Address(dns)
    if not dns.is_global or dns.is_multicast:
        raise ValueError('FP_VM_DNS must be a public IPv4 resolver')
    allowed=sorted(set(int(port) for port in ports.split(',')))
    if not allowed or min(allowed)<1 or max(allowed)>65535:
        raise ValueError('Invalid FP_VM_TCP_PORTS')
    blocked=list(DENIED)+[str(ipaddress.IPv4Network(x.strip())) for x in extra.split(',') if x.strip()]
    nets=ipaddress.collapse_addresses(ipaddress.IPv4Network(x) for x in blocked)
    rules=['flush table inet fireproject','table inet fireproject {',
           'chain local { type filter hook input priority -10; policy accept;',
           'iifname "fpvm*" drop','}',
           'chain transit { type filter hook forward priority -10; policy drop;',
           'meta nfproto != ipv4 drop','ct state invalid drop',
           'ip daddr { '+', '.join(map(str,nets))+' } iifname "fpvm*" drop']
    ports=', '.join(map(str,allowed))
    for slot in sorted(slots):
        tap,gw,ip=address(slot)
        rules.extend([f'iifname "eth0" oifname "{tap}" ip daddr {ip} ct state established,related accept',
                      f'iifname "{tap}" oifname "eth0" ip saddr {ip} ip daddr {dns} udp dport 53 accept',
                      f'iifname "{tap}" oifname "eth0" ip saddr {ip} ip daddr {dns} tcp dport 53 accept',
                      f'iifname "{tap}" oifname "eth0" ip saddr {ip} tcp dport {{ {ports} }} accept'])
    rules+=['}','chain nat_out { type nat hook postrouting priority srcnat; policy accept;',
            'oifname "eth0" ip saddr 10.77.0.0/24 masquerade','}','}']
    return '\n'.join(rules)+'\n'

def address(slot):
    if not 0<=slot<64:
        raise ValueError('Invalid TAP slot')
    return f'fpvm{slot}',f'10.77.0.{4*slot+1}',f'10.77.0.{4*slot+2}'

class Network:
    def __init__(self,uid):
        self.uid=uid
        self.lock=threading.Lock()
        self.slots={}
        self.dns=os.getenv('FP_VM_DNS','1.1.1.1')
        self.ports=os.getenv('FP_VM_TCP_PORTS','80,443')
        self.extra=os.getenv('FP_VM_DENY_CIDRS','')
        self.allowed=os.getenv('FP_VM_ALLOW_INTERNET','true').lower()=='true'
        if self.allowed:
            self.run('nft','add','table','inet','fireproject')
            self.apply()
            # Persistent TUN devices can outlive a runner process.
            for slot in range(64):
                tap=address(slot)[0]
                if os.path.isdir('/sys/class/net/'+tap):
                    self.run('ip','link','delete',tap)

    def run(self,*argv,stdin=None):
        subprocess.run(argv,check=True,timeout=10,input=stdin,text=True)

    def apply(self):
        self.run('nft','-f','-',stdin=policy(self.slots.values(),self.dns,self.ports,self.extra))

    def remove(self,key):
        with self.lock:
            if key in self.slots:
                slot=self.slots[key]
                tap=address(slot)[0]
                if os.path.isdir('/sys/class/net/'+tap):
                    self.run('ip','link','delete',tap)
                del self.slots[key]
                self.apply()

    def attach(self,key,config):
        if not self.allowed:
            raise RuntimeError('Internet disabled by server policy')
        with self.lock:
            slot=next((i for i in range(64) if i not in self.slots.values()),None)
            if slot is None:
                raise RuntimeError('TAP capacity reached')
            self.slots[key]=slot
            tap,gw,ip=address(slot)
            self.apply()
            self.run('ip','tuntap','add','dev',tap,'mode','tap','user',str(self.uid))
            self.run('ip','addr','add',gw+'/30','dev',tap)
            self.run('ip','link','set',tap,'up')
            config['network-interfaces']=[{'iface_id':'eth0','host_dev_name':tap,
                'guest_mac':f'06:00:0a:4d:00:{4*slot+2:02x}'}]
            config['boot-source']['boot_args']+=f' fp.addr={ip} fp.gw={gw} fp.dns={self.dns}'
