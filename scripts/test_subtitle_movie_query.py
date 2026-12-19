"""Runs the real MOVIE_QUERY shell command, with sudo, curl and Plex's library API faked."""
import importlib.util, json, os, stat, subprocess, tempfile, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("rep", os.path.join(HERE, "subtitle-replace.py"))
rep = importlib.util.module_from_spec(spec); spec.loader.exec_module(rep)

FAKE_LIBRARY = '''
import io, json, urllib.request
def fake(req, timeout=None):
    if req.full_url.endswith("/library/metadata/10074") and req.get_header("X-plex-token") == "tok":
        return io.BytesIO(json.dumps({"MediaContainer": {"Metadata": [{"Media": [{"Part": [{"file": "/data/media/movies/Dune (2021)/Dune (2021).mkv"}]}]}]}}).encode())
    raise OSError("not found")
urllib.request.urlopen = fake
'''


def query(*sessions):
    with tempfile.TemporaryDirectory() as tmp:
        body = json.dumps({"MediaContainer": {"size": len(sessions), "Metadata": list(sessions)}})
        open(f"{tmp}/body.json", "w").write(body)
        open(f"{tmp}/sitecustomize.py", "w").write(FAKE_LIBRARY)
        for name, script in (("sudo", "echo 'PlexOnlineToken=\"tok\"'"), ("curl", f"cat {tmp}/body.json")):
            open(f"{tmp}/{name}", "w").write("#!/bin/sh\n" + script + "\n")
            os.chmod(f"{tmp}/{name}", stat.S_IRWXU)
        env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "PYTHONPATH": tmp}
        r = subprocess.run(["sh", "-c", rep.MOVIE_QUERY], capture_output=True, text=True, env=env)
        return rep.parse_sessions(r.stdout)


def movie(key, *parts):
    return {"type": "movie", "ratingKey": key, "key": f"/library/metadata/{key}", "Media": [{"Part": list(parts)}]}


class T(unittest.TestCase):
    def test_a_session_with_a_file(self):
        d = query(movie("5", {"file": "/data/media/movies/Shrek (2001)/Shrek (2001).mkv"}))
        self.assertEqual(d["files"], ["Shrek (2001).mkv"])

    def test_a_transcoding_session_is_identified_from_the_library_and_blocks_only_that_film(self):
        d = query(movie("10074", {"decision": "transcode"}))
        self.assertIsNotNone(d)
        self.assertIsNone(rep.guard_decision(d, "Legend (2015).mkv"))
        self.assertTrue(rep.guard_decision(d, "Dune (2021).mkv").startswith(rep.THIS_MOVIE_MSG))

    def test_a_film_that_cannot_be_identified_still_stops_everything(self):
        # the other session has two parts, so counting files against sessions would hide the unknown one
        d = query(movie("7", {"file": "/a/A.mkv"}, {"file": "/a/A - part2.mkv"}), movie("999", {"decision": "transcode"}))
        self.assertIn("could not be identified", rep.guard_decision(d, "Legend (2015).mkv"))


if __name__ == "__main__":
    unittest.main()
