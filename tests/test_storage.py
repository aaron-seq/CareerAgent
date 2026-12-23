"""Tests for local storage module"""

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile

import pytest
from cryptography.fernet import Fernet, InvalidToken

from core.db.crypto import _get_key
from core.models import CVProfile, EmailDraft, JobPosting, WhatsAppDraft
from core.storage import LocalStorage

PRIVATE = "Private synthetic candidate text"


def _email(body=PRIVATE):
    return EmailDraft(
        subject="Synthetic", body=body, job_title="Engineer", company="Example"
    )


# Every way LocalStorage puts one record on disk, by the name used in test ids.
JSON_WRITERS = {
    "email": lambda storage, text: storage.save_email_draft(_email(text)),
    "whatsapp": lambda storage, text: storage.save_whatsapp_draft(
        WhatsAppDraft(
            message=text,
            click_to_chat_url="https://wa.example.com/",
            job_title="Engineer",
            company="Example",
        )
    ),
    "cv": lambda storage, text: storage.save_cv_profile(
        CVProfile(name="Synthetic Candidate", raw_text=text)
    ),
    "job": lambda storage, text: storage.save_job_posting(
        JobPosting(title="Engineer", company="Example", description=text)
    ),
}


def _tree(root) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in Path(root).rglob("*")
        if path.is_file()
    }


class TestInterruptedWrites:
    """#93: a save either publishes a complete artifact or changes nothing."""

    @pytest.mark.parametrize("save", JSON_WRITERS.values(), ids=JSON_WRITERS)
    def test_partial_write_changes_nothing_and_later_saves_and_export_work(
        self, tmp_path, disk_full, save
    ):
        storage = LocalStorage(str(tmp_path))
        save(storage, "Earlier version")
        before = _tree(tmp_path)

        with disk_full(), pytest.raises(OSError):
            save(storage, PRIVATE * 10_000)

        assert _tree(tmp_path) == before
        saved = Path(save(storage, PRIVATE))
        with ZipFile(storage.create_export_zip()) as archive:
            exported = archive.read(saved.relative_to(tmp_path).as_posix()).decode()
        assert PRIVATE in exported

    @pytest.mark.parametrize("save", JSON_WRITERS.values(), ids=JSON_WRITERS)
    def test_failed_publish_changes_nothing(
        self, tmp_path, monkeypatch, windows_file_locks, save
    ):
        storage = LocalStorage(str(tmp_path))
        save(storage, "Earlier version")
        before = _tree(tmp_path)

        def refuse(*_args):
            raise OSError("replace refused")

        monkeypatch.setattr(os, "replace", refuse)
        with pytest.raises(OSError, match="replace refused"):
            save(storage, PRIVATE)
        assert _tree(tmp_path) == before

    def test_partial_zip_is_removed_and_export_can_be_retried(
        self, tmp_path, disk_full
    ):
        storage = LocalStorage(str(tmp_path))
        storage.save_email_draft(_email())
        before = _tree(tmp_path)
        extra = {"pipeline/applications.json": PRIVATE * 10_000}

        with disk_full(), pytest.raises(OSError):
            storage.create_export_zip(extra=extra)

        # The archive is readable personal data: no fragment may stay behind.
        assert _tree(tmp_path) == before
        with ZipFile(storage.create_export_zip(extra=extra)) as archive:
            assert archive.testzip() is None

    def test_interrupted_migration_keeps_the_plaintext_original(
        self, tmp_path, disk_full
    ):
        storage = LocalStorage(str(tmp_path))
        legacy = tmp_path / "email_drafts" / "legacy.json"
        legacy.write_text(json.dumps(_email(PRIVATE * 10_000).model_dump(mode="json")))
        before = _tree(tmp_path)
        with disk_full(), pytest.raises(OSError):
            storage.encrypt_legacy_artifacts()
        assert _tree(tmp_path) == before
        assert storage.encrypt_legacy_artifacts() == 1

    @pytest.mark.parametrize("save", JSON_WRITERS.values(), ids=JSON_WRITERS)
    def test_staged_file_is_already_encrypted_and_private(
        self, tmp_path, monkeypatch, save
    ):
        storage = LocalStorage(str(tmp_path))
        staged = []
        replace = os.replace

        def inspect(source, target):
            source = Path(source)
            staged.append((source.stat().st_mode & 0o777, source.read_text()))
            replace(source, target)

        monkeypatch.setattr(os, "replace", inspect)
        saved = Path(save(storage, PRIVATE))

        assert len(staged) == 1
        mode, content = staged[0]
        assert mode == 0o600
        assert json.loads(content)["format"] == "careeragent.fernet.v1"
        assert PRIVATE not in content
        assert saved.stat().st_mode & 0o777 == 0o600

    def test_readable_export_is_a_private_file(self, tmp_path):
        path = Path(LocalStorage(str(tmp_path)).create_export_zip())
        assert path.stat().st_mode & 0o777 == 0o600


class TestExportWithUnreadableArtifacts:
    """Files damaged by an older version must not hold the rest hostage."""

    def test_damaged_files_are_named_in_the_zip_and_the_rest_is_exported(
        self, tmp_path
    ):
        storage = LocalStorage(str(tmp_path))
        good = Path(storage.save_email_draft(_email()))
        damaged = {
            "email_drafts/truncated.json": good.read_bytes()[:40],
            "cv_profiles/empty.json": b"",
            "job_postings/list.json": b"[]",
            "job_postings/half_envelope.json": b'{"format": "careeragent.fernet.v1"}',
            "whatsapp_drafts/binary.json": b"\xff\xfe\x00",
            "exports/binary.md": b"\xff\xfe\x00",
            "cv_profiles/other_key.json": json.dumps(
                {
                    "format": "careeragent.fernet.v1",
                    "ciphertext": Fernet(Fernet.generate_key()).encrypt(b"{}").decode(),
                }
            ).encode(),
        }
        for name, content in damaged.items():
            (tmp_path / name).write_bytes(content)

        with ZipFile(storage.create_export_zip(extra={"db.json": [1]})) as archive:
            names = archive.namelist()
            readme = archive.read("README.txt").decode()
            exported = archive.read(good.relative_to(tmp_path).as_posix()).decode()

        assert PRIVATE in exported
        assert "db.json" in names
        assert not set(damaged) & set(names)
        skipped, contents = readme.split("Contents:")
        assert "7 file(s) could not be read" in skipped
        assert len(storage.export_skipped) == 7
        for name, content in damaged.items():
            assert name in skipped
            assert name not in contents
            assert (tmp_path / name).read_bytes() == content  # left for recovery

    def test_complete_export_does_not_mention_unreadable_files(self, tmp_path):
        storage = LocalStorage(str(tmp_path))
        storage.save_email_draft(_email())
        with ZipFile(storage.create_export_zip()) as archive:
            assert "could not be read" not in archive.read("README.txt").decode()
        assert storage.export_skipped == []

    def test_wrong_key_fails_instead_of_exporting_an_empty_bundle(
        self, tmp_path, monkeypatch
    ):
        storage = LocalStorage(str(tmp_path))
        storage.save_email_draft(_email())
        storage.save_cv_profile(CVProfile(name="Synthetic Candidate"))
        before = _tree(tmp_path)
        monkeypatch.setenv("CAREERAGENT_ENCRYPTION_KEY", Fernet.generate_key().decode())
        _get_key.cache_clear()
        try:
            with pytest.raises(InvalidToken):
                storage.create_export_zip()
        finally:
            monkeypatch.undo()
            _get_key.cache_clear()
        assert _tree(tmp_path) == before


class TestLocalStorage:
    """Test suite for LocalStorage"""

    @pytest.fixture
    def temp_storage(self):
        """Create a temporary storage directory for testing"""
        temp_dir = tempfile.mkdtemp()
        storage = LocalStorage(storage_dir=temp_dir)
        yield storage
        # Cleanup
        shutil.rmtree(temp_dir, ignore_errors=True)

    def test_initialization(self, temp_storage):
        """Test storage initialization creates directories"""
        assert os.path.exists(temp_storage.storage_dir)
        assert os.path.exists(os.path.join(temp_storage.storage_dir, "email_drafts"))
        assert os.path.exists(os.path.join(temp_storage.storage_dir, "cv_profiles"))
        assert os.path.exists(os.path.join(temp_storage.storage_dir, "job_postings"))

    def test_save_email_draft(self, temp_storage):
        """Test saving email draft"""
        draft = EmailDraft(
            subject="Test Subject",
            body="Test body content",
            job_title="Engineer",
            company="TestCorp",
        )
        filepath = temp_storage.save_email_draft(draft)

        assert os.path.exists(filepath)
        assert filepath.endswith(".json")
        assert "TestCorp" in filepath

        # Verify contents
        with open(filepath) as f:
            data = json.load(f)
        assert data["format"] == "careeragent.fernet.v1"
        assert "Test Subject" not in json.dumps(data)
        assert (
            temp_storage.load_email_draft(os.path.basename(filepath)).subject
            == "Test Subject"
        )

    def test_save_cv_profile(self, temp_storage):
        """Test saving CV profile"""
        profile = CVProfile(
            name="John Doe",
            email="john@example.com",
            skills=["Python", "Docker"],
            raw_text="CV content",
        )
        filepath = temp_storage.save_cv_profile(profile)

        assert os.path.exists(filepath)
        assert "cv_profile" in filepath

    def test_save_job_posting(self, temp_storage):
        """Test saving job posting"""
        job = JobPosting(
            title="Senior Engineer",
            company="TechCorp",
            description="Build scalable systems",
        )
        filepath = temp_storage.save_job_posting(job)

        assert os.path.exists(filepath)
        assert "TechCorp" in filepath

    def test_list_email_drafts(self, temp_storage):
        """Test listing saved email drafts"""
        # Initially empty
        drafts = temp_storage.list_email_drafts()
        assert len(drafts) == 0

        # Save a draft
        draft = EmailDraft(
            subject="Test",
            body="Body",
            job_title="Role",
            company="Co",
        )
        temp_storage.save_email_draft(draft)

        # Should have one draft now
        drafts = temp_storage.list_email_drafts()
        assert len(drafts) == 1
        assert drafts[0].endswith(".json")

    def test_load_email_draft(self, temp_storage):
        """Test loading email draft from file"""
        draft = EmailDraft(
            subject="Load Test",
            body="Body for loading test",
            job_title="Developer",
            company="LoadCorp",
        )
        filepath = temp_storage.save_email_draft(draft)
        filename = os.path.basename(filepath)

        loaded_draft = temp_storage.load_email_draft(filename)
        assert loaded_draft.subject == "Load Test"
        assert loaded_draft.company == "LoadCorp"

    def test_create_export_zip(self, temp_storage):
        """Test creating ZIP export of all artifacts"""
        # Save some data first
        draft = EmailDraft(
            subject="Zip Test",
            body="Body",
            job_title="Role",
            company="ZipCorp",
        )
        temp_storage.save_email_draft(draft)

        zip_path = temp_storage.create_export_zip()

        assert os.path.exists(zip_path)
        assert zip_path.endswith(".zip")

    def test_saving_the_same_job_twice_keeps_one_file(self, temp_storage):
        """Real-user repro: the export held the same posting twice because
        every save_job_posting call minted a new random file."""
        job = JobPosting(title="Data Engineer", company="Beta", location="Remote")
        first = temp_storage.save_job_posting(job)
        # Same posting re-selected later carries a different score.
        second = temp_storage.save_job_posting(
            job.model_copy(update={"relevance_score": 0.8})
        )
        assert first == second
        files = os.listdir(os.path.join(temp_storage.storage_dir, "job_postings"))
        assert len(files) == 1
        other = temp_storage.save_job_posting(
            JobPosting(title="Analyst", company="Beta", location="Remote")
        )
        assert other != first

    def test_export_zip_skips_legacy_duplicate_job_files(self, temp_storage):
        from zipfile import ZipFile

        job = JobPosting(title="Data Engineer", company="Beta")
        # Two files for one posting, as written before saves were idempotent.
        temp_storage._save_json("job_postings", "job_Beta", job.model_dump())
        temp_storage._save_json("job_postings", "job_Beta", job.model_dump())
        with ZipFile(temp_storage.create_export_zip()) as archive:
            jobs = [n for n in archive.namelist() if n.startswith("job_postings/")]
        assert len(jobs) == 1

    @pytest.mark.parametrize(
        ("first", "second", "old_key"),
        [
            ("Remote - US", "Remote - UK", "dev|beta|remote"),
            ("US, CA, Santa Clara", "US, CA, San Francisco", "dev|beta|us ca"),
            # The older name of one is what the key of the other looks like now.
            ("San Jose, Costa Rica", "San Jose", "dev|beta|san jose"),
        ],
    )
    def test_backup_named_by_an_older_version_is_updated_and_exported_once(
        self, temp_storage, first, second, old_key
    ):
        """That name holds a hash of a shorter key, which several jobs can share."""
        jobs = [
            JobPosting(title="Dev", company="Beta", location=place)
            for place in (first, second)
        ]
        digest = hashlib.sha256(old_key.encode()).hexdigest()[:16]
        folder = Path(temp_storage.storage_dir, "job_postings")
        old_file = folder / f"job_Beta_{digest}.json"
        temp_storage._write_encrypted(old_file, jobs[0].model_dump())

        for _ in range(2):
            for job in reversed(jobs):
                job.description += "Updated. "
                temp_storage.save_job_posting(job)
        assert old_file.exists() and len(list(folder.iterdir())) == 2
        with ZipFile(temp_storage.create_export_zip()) as archive:
            exported = {
                data["location"]: data["description"]
                for name in archive.namelist()
                if name.startswith("job_postings/")
                for data in [json.loads(archive.read(name))]
            }
        assert exported == {place: "Updated. Updated. " for place in (first, second)}

    def test_saving_a_job_leaves_a_backup_it_cannot_read(self, temp_storage):
        """It may be the only copy, and readable again with the right key."""
        job = JobPosting(title="Dev", company="Beta", location="Berlin")
        first = Path(temp_storage.save_job_posting(job))
        first.write_bytes(b"{damaged")
        second = Path(temp_storage.save_job_posting(job))
        assert first.read_bytes() == b"{damaged"
        assert temp_storage.save_job_posting(job) == str(second) != str(first)

    def test_export_zip_includes_extra_entries_and_manifest(self, temp_storage):
        from zipfile import ZipFile

        zip_path = temp_storage.create_export_zip(
            extra={"pipeline/applications.json": [{"status": "offer"}]}
        )
        with ZipFile(zip_path) as archive:
            names = archive.namelist()
            apps = json.loads(archive.read("pipeline/applications.json"))
            manifest = archive.read("README.txt").decode()
        assert apps == [{"status": "offer"}]
        assert "pipeline/applications.json" in manifest
        assert "README.txt" in names


def test_export_leaves_out_a_sign_in_token_kept_in_the_data_folder(tmp_path):
    """Exports are meant to be shared; a token opens the person's mailbox."""
    token = tmp_path / "token.json"
    token.write_text(json.dumps({"refresh_token": "synthetic", "client_id": "x"}))
    with ZipFile(LocalStorage(str(tmp_path)).create_export_zip()) as archive:
        assert archive.namelist() == ["README.txt"]
