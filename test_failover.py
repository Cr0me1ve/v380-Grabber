"""Offline checks for endpoint fallback and cache preservation."""
import base64,http.client,json,socket,sys,unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
from account_auth import AccountSessionRejected
from direct_client import Client,CloudAPIError,CloudHTTPError,CameraAPIError,CameraLoginRequired
from v380_transport import SocksEgress

class FailoverTests(unittest.TestCase):
 def test_controller_falls_back_from_offline_and_remembers_success(self):
  peer=X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
  c=Client({'device_public_key':base64.b64encode(peer).decode(),'token':'0'*64,'device_id':1,'secret_ip':'192.0.2.1','secret_ips':['192.0.2.2'],'secret_host':'example.invalid','secret_path':'/exch'})
  attempts=[]
  def post(host,*args):
   attempts.append(host)
   if host=='192.0.2.1':raise CloudAPIError(1012)
   return {'code':1000,'tr':{'result':{'code':1000},'data':{'secure':2,'sid':1}}}
  c.post=post
  with patch('direct_client.socket.getaddrinfo',return_value=[]):c.authorize()
  self.assertEqual(attempts,['192.0.2.1','192.0.2.2']);self.assertEqual(c.c['secret_ip'],'192.0.2.2');self.assertEqual(len(c.key),32)
 def test_dispatch_failure_uses_alternate_and_preserves_cached_region(self):
  cached={'ip':'192.0.2.10','tp':{'call_port':80}};fresh={'ip':'192.0.2.20','tp':{'call_port':80}}
  c=Client({'device_id':1,'relays':[cached],'dispatch_host':'preferred.invalid'})
  hosts=[]
  class Connection:
   def __init__(self,host,*args,**kwargs):self.host=host;hosts.append(host)
   def request(self,*args):
    if self.host=='preferred.invalid':raise OSError('unavailable')
   def getresponse(self):return self
   def read(self,*args):return json.dumps({'code':2000,'data':[fresh]}).encode()
   def close(self):pass
  with patch('direct_client.http.client.HTTPConnection',Connection):c.refresh_relays()
  self.assertEqual(hosts,['preferred.invalid','dispatch.av380.net']);self.assertEqual(c.c['relays'],[cached,fresh])
 def test_relay_failure_tries_backup_and_cools_failed_address(self):
  first={'ip':'192.0.2.1'};second={'ip':'192.0.2.2'};c=Client({'relays':[first,second]});attempts=[]
  c.authorize=lambda:None;c.refresh_relays=lambda:None;c.subscribe=lambda quality:None
  c.wait_for_keyframe=lambda:[('media',{'codec':1})]
  def connect(relay):
   attempts.append(relay)
   if relay==first:raise OSError('connection reset')
  c.connect=connect;c.start()
  self.assertEqual(attempts,[first,second])
  self.assertEqual(c.relay_candidates(),[second,first])
 def test_open_relay_without_video_tries_the_next_one_with_the_same_authorization(self):
  relays=[{'ip':f'192.0.2.{i}'} for i in range(1,4)]
  client=Client({'relays':relays})
  keyframe=('media',{'codec':1,'payload':b'fake-keyframe'})
  with (
   patch.object(client,'authorize') as authorize,
   patch.object(client,'refresh_relays'),
   patch.object(client,'connect') as connect,
   patch.object(client,'subscribe'),
   patch.object(client,'wait_for_keyframe',side_effect=[TimeoutError(),[keyframe]]),
  ):
   client.start()
  authorize.assert_called_once()
  self.assertEqual([call.args[0] for call in connect.call_args_list],relays[:2])
  self.assertEqual(client.receive(),keyframe)
  self.assertEqual(client.relay_candidates(),[relays[1],relays[2],relays[0]])
 def test_partial_packet_respects_the_first_frame_deadline(self):
  client=Client({})
  receiving,writing=socket.socketpair()
  with receiving,writing,patch('direct_client.FIRST_FRAME_TIMEOUT',.03):
   client.sock=receiving
   writing.sendall(b'short')
   with self.assertRaises(TimeoutError):client.wait_for_keyframe()
 def test_resuming_live_session_skips_previous_relay_and_preserves_authorization(self):
  previous={'ip':'192.0.2.1'};alternate={'ip':'192.0.2.2'}
  client=Client({'relays':[previous,alternate]})
  client.sid=1;client.key=b'synthetic-test-key';client.active_relay=previous
  client.mark_failure();client.close()
  with patch.object(client,'authorize') as authorize,patch.object(client,'open_relay_video') as open_video:
   client.resume(1)
  authorize.assert_not_called()
  open_video.assert_called_once_with(alternate,1,timeout=3)
 def test_replicas_prefer_different_relays_from_the_same_pool(self):
  relays=[{'ip':f'192.0.2.{i}'} for i in range(1,4)]
  config={'relays':relays}
  self.assertEqual([Client(config,i).relay_candidates()[0] for i in range(1,5)],
                   [*relays,relays[0]])
 def test_occupied_relay_is_a_fallback_when_another_is_available(self):
  relays=[{'ip':f'192.0.2.{i}'} for i in range(1,4)]
  c=Client({'relays':relays},3,occupied_relays=lambda:{relays[2]['ip'],relays[0]['ip']})
  self.assertEqual(c.relay_candidates(),[relays[1],relays[2],relays[0]])
 def test_regional_controller_hostname_is_tried_through_egress_before_cached_ip(self):
  peer=X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
  config={'device_public_key':base64.b64encode(peer).decode(),'token':'0'*64,'device_id':1,
          'secret_ip':'192.0.2.1','secret_host':'example.invalid','secret_path':'/exch'}
  c=Client(config,3,egress=SocksEgress('proxy.invalid',1080))
  result={'code':1000,'tr':{'result':{'code':1000},'data':{'secure':2,'sid':1}}}
  with (
   patch('direct_client.socket.getaddrinfo',side_effect=AssertionError('Resolved the controller locally')),
   patch.object(c,'post',side_effect=[CloudAPIError(1009),result]) as post,
  ):
   c.authorize()
  self.assertEqual([call.args[0] for call in post.call_args_list],['example.invalid','192.0.2.1'])
 def test_egress_wraps_tls_connection_without_direct_fallback(self):
  route=SocksEgress.parse('proxy.invalid:1080')
  connection=route.attach(http.client.HTTPSConnection('remote.invalid'))
  create=Mock(side_effect=TimeoutError('synthetic proxy failure'))
  with patch.dict(sys.modules,{'socks':SimpleNamespace(SOCKS5=5,create_connection=create)}):
   with self.assertRaises(TimeoutError):connection.connect()
  self.assertEqual(create.call_args.args[0],('remote.invalid',443))
  self.assertTrue(create.call_args.kwargs['proxy_rdns'])
  self.assertEqual(create.call_args.kwargs['proxy_addr'],'proxy.invalid')
 def test_http_redirect_does_not_prevent_controller_fallback(self):
  peer=X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)
  c=Client({'device_public_key':base64.b64encode(peer).decode(),'token':'0'*64,'device_id':1,'secret_ip':'192.0.2.1','secret_ips':['192.0.2.2'],'secret_host':'example.invalid','secret_path':'/exch'})
  def post(host,*args):
   if host=='192.0.2.1':raise CloudHTTPError('Cloud HTTP status 301')
   return {'code':1000,'tr':{'result':{'code':1000},'data':{'secure':2,'sid':1}}}
  c.post=post
  with patch('direct_client.socket.getaddrinfo',return_value=[]):c.authorize()
  self.assertEqual(c.c['secret_ip'],'192.0.2.2')
 def test_broken_transport_prefers_backup_on_next_connection(self):
  first={'ip':'192.0.2.1'};second={'ip':'192.0.2.2'};config={'relays':[first,second]}
  client=Client(config);client.active_relay=first;client.mark_failure()
  replacement=Client(config)
  self.assertEqual(replacement.relay_candidates(),[second,first])
  with patch('direct_client.time.monotonic',return_value=10**12):
   self.assertEqual(replacement.relay_candidates(),[first,second])
 def test_stale_camera_key_refreshes_and_retries_once(self):
  c=Client({'device_public_key':'stale','token':'0'*64,'device_id':1})
  with patch.object(c,'_authorize_once',side_effect=[CameraAPIError(1103),None]) as attempt:
   with patch('account_auth.refresh_public_key',return_value='fresh') as refresh:c.authorize()
  self.assertEqual(attempt.call_count,2);refresh.assert_called_once_with('0'*64,1)
  self.assertEqual(c.c['device_public_key'],'fresh')
 def test_key_refresh_is_rate_limited_when_camera_is_unavailable(self):
  c=Client({'device_public_key':'stale','token':'0'*64,'device_id':1})
  with patch.object(c,'_authorize_once',side_effect=CameraAPIError(1103)):
   with patch('account_auth.refresh_public_key',return_value='fresh') as refresh:
    for _ in range(2):
     with self.assertRaises(CameraAPIError):c.authorize()
  self.assertEqual(refresh.call_count,1)
 def test_controller_error_requires_relogin_only_after_account_rejection(self):
  c=Client({'token':'0'*64})
  with patch.object(c,'_authorize_once',side_effect=CloudAPIError(1009)) as attempt:
   with patch('account_auth.list_cameras',side_effect=AccountSessionRejected('Account API code 401')) as check:
    for _ in range(2):
     with self.assertRaises(CameraLoginRequired):c.authorize()
   self.assertEqual(attempt.call_count,1)
   check.assert_called_once_with('0'*64)
 def test_missing_camera_with_valid_session_does_not_request_relogin(self):
  c=Client({'token':'0'*64})
  with patch.object(c,'_authorize_once',side_effect=CloudAPIError(1009)):
   with patch('account_auth.list_cameras',return_value=[]) as check:
    for _ in range(2):
     with self.assertRaises(CloudAPIError):c.authorize()
   check.assert_called_once()
if __name__=='__main__':unittest.main()
