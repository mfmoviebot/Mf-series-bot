def test_admin_membership():
    owner=10; admins={20}
    assert 10==owner or 10 in admins
    assert 20==owner or 20 in admins
    assert not (30==owner or 30 in admins)
