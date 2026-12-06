"""Shared building blocks for the Python Kinesis consumers.

stream-processor and alerting-service both read the same stream with the same
failure modes (restarts, throttling, expired iterators, poison records), so the
read loop lives here once instead of being copied into each service.
"""
