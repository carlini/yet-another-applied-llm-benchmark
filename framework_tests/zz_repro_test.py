def test_nested_getsource():
    import inspect
    def check():
        return True
    src = inspect.getsource(check)
    assert "return True" in src
