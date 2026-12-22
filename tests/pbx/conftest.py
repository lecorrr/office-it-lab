import os
import shutil
from collections.abc import Iterator

import pytest

from officeit.adapters.asterisk import OfficeMode
from officeit.core.company import Company
from tests.conftest import TODAY
from tests.pbx.office import Office, running_office


@pytest.fixture(scope="session")
def running(company: Company, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Office]:
    if shutil.which("asterisk") is None:
        if os.environ.get("CI"):
            pytest.fail("asterisk is not installed in the pipeline")
        pytest.skip("install asterisk to place real calls")
    telephony = company.telephony
    queues = {key: item.model_copy(update={"wait_s": 5}) for key, item in telephony.queues.items()}
    quick = telephony.model_copy(update={"manager_ring_s": 2, "queues": queues})
    impatient = company.model_copy(update={"telephony": quick})
    folder = tmp_path_factory.mktemp("office")
    with running_office(folder, impatient, impatient.staff_on(TODAY)) as office:
        yield office


@pytest.fixture
def office(running: Office) -> Iterator[Office]:
    """The office during working hours, with no phone switched on yet."""
    running.pbx.set_mode(OfficeMode.OPEN)
    running.owners.clear()
    running.provider.answer_after_s = 0.3
    running.provider.received.clear()
    yield running
    running.hang_up_all()
