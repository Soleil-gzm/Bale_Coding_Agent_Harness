import time


def retry(fn, attempts=3, base_delay=0.5, retry_on=(Exception,), sleep=time.sleep):
    """Call fn(); on a retryable exception wait and try again.

    Waits base_delay, then 2*base_delay, 4*base_delay, ... between attempts.
    Exceptions not in retry_on propagate immediately. After the last attempt
    the last exception propagates.
    """
    raise NotImplementedError
