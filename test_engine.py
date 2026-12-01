import unittest
from engine import *
class DemoTests(unittest.TestCase):
    def test_all_scenarios(self):
        for scenario in SCENARIOS:
            for trigger in TRIGGERS[:3]:
                r=scripted_record(scenario,trigger)
                self.assertEqual(r['trigger'],trigger)
                self.assertTrue(r['reason'])
                self.assertEqual(r['status'],'Simulated SMS queued')
    def test_normal_call(self):
        with self.assertRaises(ValueError): scripted_record('Delivery confirmation','Answered normally')
    def test_empty(self):
        with self.assertRaises(ValueError): make_record('','message','',False,'Busy')
    def test_priority(self):
        self.assertEqual(priority('not urgent'),'Normal')
        self.assertTrue(priority('urgent').startswith('Urgent'))
    def test_readback(self):
        self.assertIn('delivery',assistant_question(4,{'reason':'delivery','callback':'today'}))
    def test_sms_privacy(self):
        self.assertIn('no SMS sent',sms_preview())
        self.assertNotIn('Daniel',sms_preview())
    def test_custom(self):
        r=make_record(' Ama ',' Callback ','',False,'Busy',duration=12.4)
        self.assertEqual(r['caller'],'Ama'); self.assertEqual(r['duration'],12); self.assertEqual(r['callback'],'Not specified')
if __name__=='__main__':unittest.main()
