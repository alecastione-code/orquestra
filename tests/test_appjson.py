import json, os, tempfile, time, unittest
from unittest import mock
from orquestra import appjson


class TestAppJson(unittest.TestCase):
    def test_so_rele_o_que_mudou(self):
        with tempfile.TemporaryDirectory() as d:
            pasta = os.path.join(d, "a", "b"); os.makedirs(pasta)
            for i in range(3):
                with open(os.path.join(pasta, "local_%d.json" % i), "w") as f:
                    json.dump({"cliSessionId": "c%d" % i}, f)
            appjson._cache.clear()
            with mock.patch.object(appjson.config, "sessoes_app", return_value=d):
                self.assertEqual(len(appjson.ler_todas()), 3)
                with mock.patch.object(appjson.json, "load", side_effect=AssertionError("releu sem mudar")):
                    self.assertEqual(len(appjson.ler_todas()), 3)
                p = os.path.join(pasta, "local_1.json")
                with open(p, "w") as f:
                    json.dump({"cliSessionId": "c1", "isArchived": True, "x": 1}, f)
                os.utime(p, (time.time() + 5, time.time() + 5))
                r = {x["cliSessionId"]: x for x in appjson.ler_todas()}
                self.assertTrue(r["c1"]["isArchived"])
                r["c1"]["mexi"] = 1                                  # cópia: mexer não suja o cache
                self.assertNotIn("mexi", {x["cliSessionId"]: x for x in appjson.ler_todas()}["c1"])
                os.remove(os.path.join(pasta, "local_0.json"))
                self.assertEqual(len(appjson.ler_todas()), 2)


if __name__ == "__main__":
    unittest.main()
