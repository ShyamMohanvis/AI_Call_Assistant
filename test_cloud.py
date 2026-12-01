import io, tempfile, unittest, wave
from unittest.mock import patch,Mock
from cloud import *
from storage import LocalStore
from engine import scripted_record
class CloudTests(unittest.TestCase):
    def test_audio(self):
        raw=b'\x00\x00'*16000
        wav=wav_from_pcm(raw,16000)
        self.assertEqual(pcm_from_wav(wav),raw)
        with self.assertRaises(ValueError):pcm_from_wav(wav_from_pcm(raw))
    def test_clean(self):
        self.assertEqual(clean_fields('{"name":" Ama ","urgent":"true","reason":123}'),{'name':'Ama','reason':'','callback':'','urgent':False})
        with self.assertRaises(ValueError):clean_fields('[]')
    @patch('cloud.requests.post')
    def test_groq_chat(self,p):
        p.return_value=Mock(ok=True);p.return_value.json.return_value={'choices':[{'message':{'content':'Hello'}}]}
        self.assertEqual(groq_reply('fake',[{'role':'user','content':'Hi'}]),'Hello')
        self.assertEqual(p.call_args.kwargs['json']['model'],GROQ_MODEL)
        self.assertEqual(p.call_args.kwargs['headers']['Authorization'],'Bearer fake')
    @patch('cloud.requests.post')
    def test_groq_stt(self,p):
        p.return_value=Mock(ok=True);p.return_value.json.return_value={'text':' Hello '}
        self.assertEqual(groq_stt('fake',wav_from_pcm(b'\x00\x00'*16000,16000)),'Hello')
    @patch('cloud.requests.post')
    def test_groq_tts(self,p):
        data=wav_from_pcm(b'\x00\x00'*100);p.return_value=Mock(ok=True,content=data)
        self.assertEqual(groq_tts('fake','hello'),data)
    @patch('cloud.requests.post')
    def test_http_error(self,p):
        p.return_value=Mock(ok=False,status_code=429)
        with self.assertRaisesRegex(CloudError,'429'):groq_chat('fake',[])
    @patch('cloud.groq_chat')
    def test_extract(self,p):
        p.return_value='{"name":"Ama","reason":"Delivery","urgent":true}'
        r=extract_fields('Groq','fake',[{'role':'assistant','content':'made up'},{'role':'user','content':'Ama'}],GROQ_MODEL)
        self.assertNotIn('made up',str(p.call_args));self.assertTrue(r['urgent'])
    def test_live_input_guard(self):
        with self.assertRaises(ValueError):gemini_turn('fake',[])
        with self.assertRaises(CloudError):gemini_turn('',[],text='hello')
    def test_sqlite(self):
        with tempfile.TemporaryDirectory() as t:
            db=LocalStore(t+'/db.sqlite3');r=scripted_record('Delivery confirmation','Busy');db.put(r)
            r['read']=True;db.put(r);self.assertEqual(db.load(),[r]);db.delete(r['id']);self.assertEqual(db.load(),[])
            db.put(r);db.clear();self.assertEqual(db.load(),[])
if __name__=='__main__':unittest.main()
