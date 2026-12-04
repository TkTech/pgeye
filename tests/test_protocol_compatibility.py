from __future__ import annotations

from google.protobuf.descriptor_pb2 import DescriptorProto

from apps.ingest.proto import pgeye_pb2


def test_retired_wire_tags_stay_reserved() -> None:
    """Check retired tags against the reserved ranges in the compiled descriptors."""
    retired = {
        "StatementSample": {3, 5, 8},
        "LongQuery": {8},
        "DatabaseSample": {3},
        "TableSample": {2, 3},
        "IndexUsageSample": {2, 3},
        "TableIoSample": {2, 3},
        "BgwriterSample": {3},
        "IoSample": {2, 3},
    }
    for name, tags in retired.items():
        descriptor = DescriptorProto()
        pgeye_pb2.DESCRIPTOR.message_types_by_name[name].CopyToProto(descriptor)
        for tag in tags:
            assert any(r.start <= tag < r.end for r in descriptor.reserved_range), (name, tag)
