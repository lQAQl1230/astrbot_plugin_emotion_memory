import unittest
from astrbot_plugin_emotion_memory.core.policy import local_judge
from astrbot_plugin_emotion_memory.core import health

class SyncTests(unittest.TestCase):
    def test_rescue(self):
        for texts in ([], ["我说的不是你"], ["他说你真棒"], ["你真棒？"], ["“你真棒”"], ["你真棒","我讨厌你"]):
            self.assertIsNone(local_judge(texts))
        self.assertTrue(local_judge(["抱抱你！"])["soothing"])
        self.assertEqual(local_judge(["你今天挺好看的。"])["deltas"][0]["tier"],"mid")
        self.assertEqual(local_judge(["你没救了"])["deltas"][0]["dir"],"down")
    def test_health(self):
        b = {}
        row = dict(fallback_used=True,local_rescue=True,judge_errors=["timeout"])
        health.record(b,row,False,600)
        s=health.summary(b,600)["1h"]
        self.assertEqual((s["local_rescue"],s["rescued"]),(1,0))
        self.assertEqual(health.summary(b,600+86400*8)["7d"]["local_rescue"],0)
