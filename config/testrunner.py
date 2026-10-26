"""تشغيل الاختبارات على أكثر من عملية. --parallel=1 يُبقي عملية واحدة."""

import os

from django.test.runner import DiscoverRunner


class SunflowerRunner(DiscoverRunner):
    def __init__(self, parallel=0, **kwargs):
        if parallel == 0:
            parallel = os.cpu_count() or 1
        super().__init__(parallel=parallel, **kwargs)
