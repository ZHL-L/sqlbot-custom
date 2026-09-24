"""Audit timestamps must satisfy SQLModel's timezone-aware datetime type."""

import unittest
from pathlib import Path


class SystemLogTimezoneTest(unittest.TestCase):
    def test_system_log_uses_timezone_aware_default(self):
        source = (
            Path(__file__).resolve().parents[1]
            / 'backend/common/audit/models/log_model.py'
        ).read_text(encoding='utf-8')
        system_log_source = source.split('class SystemLog(SQLModel, table=True):', 1)[1].split(
            'class SystemLogInfo(BaseModel):', 1
        )[0]
        self.assertIn('datetime.now(timezone.utc)', system_log_source)
        self.assertNotIn(
            'create_time: datetime = Field(default_factory=datetime.now)',
            system_log_source,
        )


if __name__ == '__main__':
    unittest.main()
