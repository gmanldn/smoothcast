"""Room membership invariants using a deterministic clock and fake key digests."""
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from federation_membership import MAX_MEMBERS, Member, RoomMembership
from federation_policy import Capability, Role


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def key(i):
    return i.to_bytes(32, 'big')


@pytest.fixture
def room(monkeypatch):
    monkeypatch.setattr('federation_pin.generate_pin', lambda: '01234567')
    return RoomMembership('Room', clock=Clock())


def admit(room, i=1, source='8.8.8.8'):
    return room.admit_guest(source, 'Room', '01234567', key(i))


def test_closed_wrong_pin_and_wrong_room(room):
    assert admit(room) is None
    room.rotate_pin()
    assert room.admit_guest('8.8.8.8', 'Other', '01234567', key(1)) is None
    assert room.admit_guest('8.8.8.8', 'Room', '99999999', key(1)) is None
    member = admit(room)
    assert member is not None and member.role is Role.GUEST
    assert room.member_for_verified_key(key(1)) is member


def test_guest_cannot_escalate_or_forge_handles(room):
    room.rotate_pin()
    member = admit(room)
    assert room.allows(member, Capability.ROOM_CONTROL)
    for capability in (Capability.SITE_ADVERTISE, Capability.WAN_ADMIN, Capability.MEMBERSHIP_ADMIN):
        assert not room.allows(member, capability)
    assert not room.allows(Member(key(1), Role.GUEST), Capability.ROOM_READ)
    assert not room.allows(Member(key(1), Role.LOCAL_OWNER), Capability.WAN_ADMIN)
    assert not room.allows(member, 'room:read')
    assert admit(room) is None
    assert room.member_for_verified_key(key(1)) is member


def test_owner_approval_invalidates_old_handle(room):
    room.rotate_pin()
    member = admit(room)
    assert room.approve_site(member)
    new = room.member_for_verified_key(key(1))
    assert new is not None and new.role is Role.SITE
    assert room.allows(new, Capability.SITE_ADVERTISE)
    assert not room.allows(new, Capability.WAN_ADMIN)
    assert not room.allows(member, Capability.ROOM_READ)
    assert not room.revoke(member)
    assert not room.approve_site(new)
    assert admit(room) is None
    assert room.member_for_verified_key(key(1)) is new


def test_rotation_preserves_members_close_invalidates(room):
    room.rotate_pin()
    old = admit(room)
    room.rotate_pin()
    assert room.allows(old, Capability.MEDIA_READ)
    room.close()
    assert not room.allows(old, Capability.ROOM_READ)
    assert room.member_for_verified_key(key(1)) is None
    assert admit(room) is None
    room.rotate_pin()
    new = admit(room)
    assert new is not None and new is not old
    assert not room.allows(old, Capability.ROOM_READ)
    assert room.allows(new, Capability.ROOM_READ)


def test_revoke_and_cross_room_handles(room):
    room.rotate_pin()
    member = admit(room)
    other = RoomMembership('Room', clock=Clock())
    other.rotate_pin()
    other_member = admit(other)
    assert not other.allows(member, Capability.ROOM_READ)
    assert not other.revoke(member)
    assert not other.approve_site(member)
    assert other.allows(other_member, Capability.ROOM_READ)
    assert room.revoke(member)
    assert not room.revoke(member)
    assert not room.allows(member, Capability.ROOM_READ)
    assert room.member_for_verified_key(key(1)) is None
    assert admit(room) is None
    room.rotate_pin()
    assert admit(room) is None
    assert not room.allows(member, Capability.ROOM_CONTROL)


@pytest.mark.parametrize('invalid', [None, 'x'*32, b'', b'x'*31, b'x'*33, bytearray(32)])
def test_invalid_key_fails_closed(room, invalid):
    room.rotate_pin()
    assert room.admit_guest('8.8.8.8', 'Room', '01234567', invalid) is None
    assert room.member_for_verified_key(invalid) is None
    assert not room.allows(Member(invalid, Role.GUEST), Capability.ROOM_READ)
    assert admit(room) is not None


def test_capacity_bound(monkeypatch):
    monkeypatch.setattr('federation_pin.generate_pin', lambda: '01234567')
    clock = Clock()
    room = RoomMembership('Room', clock=clock)
    room.rotate_pin()
    for i in range(MAX_MEMBERS):
        clock.now = float(i*600)
        room.rotate_pin()
        assert admit(room, i) is not None
    clock.now += 600
    assert admit(room, MAX_MEMBERS) is None
    member = room.member_for_verified_key(key(0))
    assert room.revoke(member)
    assert admit(room, MAX_MEMBERS) is None
    room.close()
    room.rotate_pin()
    assert admit(room, MAX_MEMBERS) is not None


def test_concurrent_duplicate_admission(room):
    room.rotate_pin()
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda i: admit(room, source=f'8.8.8.{i}'), range(1, 25)))
    admitted = [m for m in results if m is not None]
    assert len(admitted) == 1
    assert room.member_for_verified_key(key(1)) is admitted[0]


def test_close_serializes_with_admission(room, monkeypatch):
    room.rotate_pin()
    entered, proceed, closing = threading.Event(), threading.Event(), threading.Event()
    original = room._pin.check

    def delayed(*args):
        result = original(*args)
        entered.set()
        assert proceed.wait(2)
        return result

    def close():
        closing.set()
        room.close()

    monkeypatch.setattr(room._pin, 'check', delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(admit, room)
        try:
            assert entered.wait(2)
            closer = pool.submit(close)
            assert closing.wait(2)
        finally:
            proceed.set()
        member = future.result(timeout=2)
        closer.result(timeout=2)
    assert member is not None
    assert not room.allows(member, Capability.ROOM_READ)
    assert room.member_for_verified_key(key(1)) is None
