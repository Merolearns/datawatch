"""Schema binding (track UB).

The track JZ group of the acks facade lives here: the single
name acks binds from ack_schema, the warning acknowledgement
schema initializer. acks re-exports the name here so existing
callers are unchanged, and store keeps resolving it through
acks; the identity chain leaf to acks to store holds at every
hop. Patch the body in ack_schema, the canonical module; this
module only binds the identical object. Leaf module: imports
ack_schema only. ack_schema never imports acks or store
(verified across its full transitive closure), so this leaf
adds no cycle; ack_schema's own deliberate bottom-import cycle
with ack_schema_genesis is untouched and both import orders
hold.
"""

import ack_schema as _ack_schema_module

_init_warning_acknowledgements = (
    _ack_schema_module._init_warning_acknowledgements
)
