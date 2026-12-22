"""1.12.0: the folder that holds all shares is given to DocWeb once, and folders are chosen in the web page."""
import os
import shutil
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from ftc import common
from tests import test_regression as base


def mounted(*paths):
    """Pretend that exactly these folders are mount points."""
    real = {os.path.realpath(p) for p in paths}
    return patch("os.path.ismount", lambda p: os.path.realpath(p) in real)


class MountTests(base.Env):
    collections = [{"name": "Contracts", "path": "Contracts"}]

    def test_whole_pool_counts_as_mounted(self):
        with mounted(self.shares):
            self.assertTrue(common.on_mount(self.src, self.shares))
        with mounted():
            self.assertFalse(common.on_mount(self.src, self.shares))
        with mounted(self.tmp):
            self.assertFalse(common.on_mount(self.src, self.shares))

    def document(self, rel):
        f = self.shares / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        base.make_pdf(f, [[f.stem]])
        base.old(f)

    def statuses(self):
        return {r["rel_path"]: r["status"] for r in self.worker().reg.files(collection="Contracts")}

    def test_dataset_that_disappears_holds_its_files(self):
        """A locked dataset leaves an empty folder. One file is far below the limits of the other guard."""
        self.document("Contracts/Cleaning.pdf")
        self.document("Contracts/Lifts/Lift.pdf")
        lifts = self.src / "Lifts"
        with mounted(self.shares, lifts):
            self.run_once()
        for f in lifts.iterdir():
            f.rename(self.tmp / f.name)
        with mounted(self.shares):
            self.run_once()
            self.run_once()
            self.assertEqual(self.statuses()["Lifts/Lift.pdf"], "success")
            w = self.worker()
            self.assertEqual(w.reg.get_state("retire_hold:Contracts")["count"], 1)
            # released by a person, because the dataset is gone for good
            w.reg.set_state("retire_allow:Contracts", True)
            self.run_once()
        self.assertEqual(self.statuses()["Lifts/Lift.pdf"], "orphan")
        self.assertEqual(self.statuses()["Cleaning.pdf"], "success")

    def test_dataset_removed_with_its_folder_is_held_too(self):
        self.document("Contracts/Cleaning.pdf")
        self.document("Contracts/Lifts/Lift.pdf")
        with mounted(self.shares, self.src / "Lifts"):
            self.run_once()
        shutil.rmtree(self.src / "Lifts")
        with mounted(self.shares):
            self.run_once()
        self.assertEqual(self.statuses()["Lifts/Lift.pdf"], "success")

    def test_same_file_elsewhere_is_no_move_while_the_dataset_is_gone(self):
        self.document("Contracts/Cleaning.pdf")
        self.document("Contracts/Lifts/Lift.pdf")
        with mounted(self.shares, self.src / "Lifts"):
            self.run_once()
        (self.src / "Lifts/Lift.pdf").rename(self.src / "Lift.pdf")
        with mounted(self.shares):
            self.run_once()
        self.assertEqual(self.statuses(), {"Cleaning.pdf": "success", "Lifts/Lift.pdf": "success", "Lift.pdf": "success"})

    def test_dataset_that_disappears_between_reading_and_judging(self):
        self.document("Contracts/Cleaning.pdf")
        self.document("Contracts/Lifts/Lift.pdf")
        lifts = self.src / "Lifts"
        with mounted(self.shares, lifts):
            self.run_once()
        w = self.worker()
        walk = w.walk

        def cut(*a, **k):
            (lifts / "Lift.pdf").rename(self.tmp / "Lift.pdf")
            yield from walk(*a, **k)
            here.stop()
            gone.start()

        here, gone = mounted(self.shares, lifts), mounted(self.shares)
        here.start()
        w.walk = cut
        try:
            w.scan(w.collections()[0])
        finally:
            gone.stop()
        self.assertEqual(self.statuses()["Lifts/Lift.pdf"], "success")

    def test_deleted_file_in_a_mounted_dataset_is_retired(self):
        self.document("Contracts/Cleaning.pdf")
        self.document("Contracts/Lifts/Lift.pdf")
        with mounted(self.shares, self.src / "Lifts"):
            self.run_once()
            (self.src / "Lifts/Lift.pdf").unlink()
            self.run_once()
        self.assertEqual(self.statuses()["Lifts/Lift.pdf"], "orphan")

    def test_change_from_single_folders_to_the_whole_pool(self):
        self.document("Contracts/Cleaning.pdf")
        with mounted(self.src):
            self.run_once()
        with mounted(self.shares):
            self.run_once()
        self.assertIsNone(self.worker().reg.get_state("retire_hold:Contracts"))
        self.assertEqual(self.statuses(), {"Cleaning.pdf": "success"})


class SeveralSourcesTests(MountTests):
    collections = [{"name": "Contracts", "paths": ["Contracts", "Office"]}]

    def lose(self, dataset):
        for f in (self.shares / dataset).iterdir():
            f.rename(self.tmp / f.name)

    def test_a_held_dataset_does_not_stop_learning_others(self):
        lifts, keys = self.src / "Lifts", self.shares / "Office/Keys"
        for rel in ("Contracts/Cleaning.pdf", "Contracts/Lifts/Lift.pdf", "Office/Plan.pdf"):
            self.document(rel)
        with mounted(self.shares, lifts):
            self.run_once()
        self.lose("Contracts/Lifts")
        self.document("Office/Keys/Key.pdf")
        with mounted(self.shares, keys):
            self.run_once()
        self.lose("Office/Keys")
        with mounted(self.shares):
            self.run_once()
        self.assertEqual(set(self.statuses().values()), {"success"})
        self.assertEqual(self.worker().reg.get_state("retire_hold:Contracts")["count"], 2)

    def test_hold_stays_while_a_folder_cannot_be_checked(self):
        lifts = self.src / "Lifts"
        for rel in ("Contracts/Lifts/Lift.pdf", "Office/Plan.pdf", "Office/Old.pdf"):
            self.document(rel)
        with mounted(self.shares, lifts):
            self.run_once()
        self.lose("Contracts/Lifts")
        self.document("Contracts/Cleaning.pdf")
        with mounted(self.shares):
            self.run_once()
            self.assertTrue(self.worker().reg.get_state("retire_hold:Contracts"))
            self.src.rename(self.tmp / "away")                 # not found now
            (self.shares / "Office/Old.pdf").unlink()
            self.run_once()
        self.assertTrue(self.worker().reg.get_state("retire_hold:Contracts"))

    def test_the_number_shown_is_everything_that_a_release_lets_go(self):
        self.write_cfg(retire_guard_min=0, retire_guard_ratio=0.0)
        for rel in ("Contracts/Cleaning.pdf", "Contracts/Lifts/Lift.pdf", "Office/Plan.pdf", "Office/Old.pdf"):
            self.document(rel)
        with mounted(self.shares, self.src / "Lifts"):
            self.run_once()
        self.lose("Contracts/Lifts")
        (self.shares / "Office/Old.pdf").unlink()
        with mounted(self.shares):
            self.run_once()
        self.assertEqual(self.worker().reg.get_state("retire_hold:Contracts")["count"], 2)


class OwnFolderTests(base.T09Web):
    """The Text Library and the settings lie in the same pool as the documents."""

    def write_cfg(self, **over):
        self.library, self.state = self.shares / "S/TextLibrary", self.shares / "apps/docweb"
        (self.library / "Alpha").mkdir(parents=True, exist_ok=True)
        (self.state / "config").mkdir(parents=True, exist_ok=True)
        super().write_cfg(**over)

    def test_own_folders_cannot_be_chosen(self):
        ck = self.login("admin1")
        listing = self.req("GET", "/folders/add?at=S", cookie=ck)[2]
        self.assertIn("<span>Alpha</span></a>", listing)
        self.assertNotIn("<span>TextLibrary</span></a>", listing)
        self.assertNotIn("<span>docweb</span></a>", self.req("GET", "/folders/add?at=apps", cookie=ck)[2])
        token = self.csrf(ck)
        for path in ("S/TextLibrary", "S/TextLibrary/Alpha", "apps/docweb", "apps/docweb/config"):
            with self.subTest(path=path):
                page = self.req("GET", "/folders/add?at=" + urllib.parse.quote(path), cookie=ck)[2]
                self.assertIn("belongs to DocWeb itself", page)
                st, _, body = self.req("POST", "/admin/collections", {"csrf": token, "path": path, "name": "Own", "library": "1"}, ck)
                self.assertNotEqual(st, 303)
                self.assertIn("belongs to DocWeb itself", body)
                self.assertIn("belongs to DocWeb itself",
                              self.req("GET", f"/folders/place?collection=Alpha&at={urllib.parse.quote(path)}", cookie=ck)[2])

    def test_second_copies_never_land_in_own_folders(self):
        """The copies go to <place>/<collection>, so the parent of the state folder is no place for a collection called docweb."""
        w = self.worker()
        self.assertIsNone(w.place_problem("apps", "Alpha"))
        self.assertIn("belongs to DocWeb itself", w.place_problem("apps", "docweb"))
        self.assertIn("belongs to DocWeb itself", w.place_problem("apps/docweb", "Alpha"))

    def test_own_folder_written_in_the_settings_is_not_scanned(self):
        w = self.worker()
        w.cfg["require_mounts"] = False
        self.assertIn("belongs to DocWeb itself", w.source_problem({"name": "X"}, {"path": "S/TextLibrary/Alpha", "label": "x"}))

    def test_hidden_and_retired_folders_cannot_be_pasted(self):
        ck = self.login("admin1")
        for path in ("S/Alpha/_Retired", "S/.zfs/snapshot/a", "S/#recycle"):
            (self.shares / path).mkdir(parents=True, exist_ok=True)
            with self.subTest(path=path):
                page = self.req("GET", "/folders/add?at=" + urllib.parse.quote(path), cookie=ck)[2]
                self.assertIn("cannot be chosen", page)
                self.assertEqual(self.req("POST", "/admin/collections", {"csrf": self.csrf(ck), "path": path, "name": "H", "library": "1"}, ck)[0], 400)

    def test_walk_skips_own_folders(self):
        for place in (self.library / "Alpha", self.state / "config"):
            base.make_pdf(place / "copy.pdf", [["own"]])
        w = self.worker()
        everything = {"name": "All", "labelled": False, "exclude": [], "sources": [{"path": "S", "label": "S"}, {"path": "apps", "label": "apps"}]}
        found = [rel for _, rel, _, _ in w.walk(everything)]
        self.assertTrue(found)
        self.assertFalse([rel for rel in found if "copy.pdf" in rel], found)

    def test_missing_folder_with_the_whole_pool_asks_for_no_yaml(self):
        ck = self.login("admin1")
        with mounted(self.shares):
            page = self.req("GET", "/folders/add?at=S/Nowhere", cookie=ck)[2]
        self.assertIn("was not found", page)
        self.assertNotIn("volumes:", page)


# only the new tests, not those inherited from the regression suite
for _name in [n for n in dir(base.T09Web) if n.startswith("test_")]:
    setattr(OwnFolderTests, _name, None)
for _name in [n for n in vars(MountTests) if n.startswith("test_")]:
    setattr(SeveralSourcesTests, _name, None)

if __name__ == "__main__":
    unittest.main()
