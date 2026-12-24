"""Keys of the resource status registry."""

from akkudoktoreos.devices.devices import ResourceKey


class TestResourceKey:
    def test_equal_keys_share_a_hash_and_others_do_not(self) -> None:
        keys = [ResourceKey(resource_id=f"device{number}") for number in range(5)]
        keys += [
            ResourceKey(resource_id="ab", actuator_id="c"),
            ResourceKey(resource_id="a", actuator_id="bc"),
        ]
        assert len({hash(key) for key in keys}) == len(keys)
        assert hash(ResourceKey(resource_id="device0")) == hash(keys[0])
