"""不联网、不开浏览器的基础测试：python -m unittest discover tests"""
import os, pathlib, tempfile, unittest

os.environ["AUTOPILOT_DATA"] = tempfile.mkdtemp(prefix="autopilot_test_")

from autopilot import collect, core, editor, materials, browsers  # noqa: E402


class T(unittest.TestCase):
    def test_mix_caption(self):
        import random
        from autopilot import pipeline
        parts = core.load_preset()["caption_parts"]
        rng = random.Random(0)
        caps = {pipeline.mix_caption(parts, 3, rng) for _ in range(30)}
        self.assertGreater(len(caps), 25)                      # 几乎不重复
        for c in caps:
            self.assertIn("#minipig", c)
            self.assertNotIn("kunekune", c)
            self.assertEqual(len(c.splitlines()[1].split()), 2 + parts["tags_count"])

    def test_topics(self):
        self.assertRaises(ValueError, core.valid_topic, "../x")
        core.new_topic("corgi_t", "piglet", "柯基")
        with core.topic("corgi_t"):
            cfg = core.load_cfg()
            self.assertEqual(cfg["preset"], "corgi_t")
            self.assertIn("topics", str(core.materials_dir(cfg)))
            self.assertIn("corgi_t", str(materials.index_file()))
            self.assertRaises(RuntimeError, core.save_cfg, cfg)   # 题材视图不能直接保存
        self.assertEqual(core.load_cfg()["preset"], "piglet")

    def test_config_and_preset(self):
        cfg = core.load_cfg()
        self.assertEqual(cfg["preset"], "piglet")
        p = core.load_preset(cfg)
        t = p["templates"][cfg["edit"]["template"]]
        self.assertEqual(len(t["cuts"]) - 1, len(t["slots"]))

    def test_parse_post(self):
        h = ('<meta property="og:url" content="https://www.instagram.com/pignic_cafe/reel/ABCdef123/" />'
             '<meta property="og:description" content="12.5K likes, 30 comments - pignic_cafe on May 1: &quot;so cute&quot;" />')
        p = collect.parse_post("ABCdef123", h)
        self.assertEqual(p["author"], "pignic_cafe")
        self.assertTrue(p["is_video"])
        self.assertEqual(p["likes"], 12500)

    def test_judge(self):
        preset = core.load_preset()
        good = {x.lower() for x in preset["collect"]["good_creators"]}
        base = {"is_video": True, "caption": "", "likes": 100, "look": 0.3}
        self.assertTrue(collect.judge({**base, "author": "pignic_cafe"}, preset, good)[0])
        self.assertFalse(collect.judge({**base, "author": "justlovepig", "likes": 10 ** 6}, preset, good)[0])
        self.assertFalse(collect.judge({**base, "author": "someone", "caption": "Cr: @x"}, preset, good)[0])
        self.assertTrue(collect.judge({**base, "author": "someone", "likes": 60000, "look": 0}, preset, good)[0])

    def test_name_and_proxy(self):
        a, c, w, h = materials.parse_name(pathlib.Path("Video by pignic_cafe [DfzPUGCiuc7] 1080x1920.mp4"))
        self.assertEqual((a, c, w, h), ("pignic_cafe", "DfzPUGCiuc7", 1080, 1920))
        self.assertEqual(browsers.proxy_arg("1.2.3.4:1080:u:p")["username"], "u")
        self.assertEqual(browsers.proxy_arg("socks5://u:p@h:9")["server"], "socks5://h:9")

    def test_windows_avoid_cuts(self):
        c = {"fps_a": 4, "dur": 10.0, "motion": [1.0] * 40, "look": [0.2] * 40, "sharp": [300.0] * 40, "cuts": [5.0]}
        ws = editor.windows(c, 2.0)
        self.assertTrue(ws)
        self.assertFalse(any(s < 5.0 < s + 2.0 for s, *_ in ws))


if __name__ == "__main__":
    unittest.main()
