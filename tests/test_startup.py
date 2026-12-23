import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import bootstrap


class StartupTests(unittest.TestCase):
    def test_reuse_running_local_server(self):
        with (
            patch.object(bootstrap, "_service_ready", return_value=True) as ready,
            patch.object(bootstrap.webbrowser, "open") as browse,
            patch.object(bootstrap.subprocess, "call") as launch,
        ):
            bootstrap.start_server(Path("python"), "0.0.0.0", 18111, open_browser=True)
            ready.assert_called_once_with("http://127.0.0.1:18111/")
            browse.assert_called_once_with("http://127.0.0.1:18111/")
            launch.assert_not_called()

    def test_only_back_up_project_venv_and_keep_existing_files(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            env = root / ".venv"
            env.mkdir()
            (env / "marker").write_text("saved")
            with patch.object(bootstrap, "ROOT", root), patch.object(bootstrap, "VENV_DIR", env):
                with self.assertRaises(SystemExit):
                    bootstrap.backup_venv()
                (env / "pyvenv.cfg").touch()
                bootstrap.backup_venv()
            backup, = root.glob(".venv-backup-*/.venv")
            self.assertEqual((backup / "marker").read_text(), "saved")
            self.assertFalse(env.exists())
