from trpg_service.storage.group_job_manager import DatabaseGroupJobManager


def test_group_job_manager_does_not_expose_prepare_private_scaffold_api():
    assert not hasattr(DatabaseGroupJobManager, "record_private_input")
    assert not hasattr(DatabaseGroupJobManager, "record_private_input_async")
    assert not hasattr(DatabaseGroupJobManager, "latest_prepared_bundle_for_group")
