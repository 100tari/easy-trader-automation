# Project Guidelines & Agent Instructions

## TDD — Mandatory for all source changes

Every production change must follow red-green-refactor TDD:

1. **Red**: Write a failing unit test that reproduces the bug or specifies the new behavior. Run it and verify it fails.
2. **Green**: Write the minimum production code to make the test pass. No speculative features or unrequested abstractions.
3. **Refactor**: Clean up while keeping all tests green.
4. **Commit**: One commit per task/fix. Run full test suite (`python -m unittest discover -p "test_*.py"`) and verify green before committing.
5. **No production code without a failing test first.**
