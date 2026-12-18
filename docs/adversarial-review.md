# Reviewing safety and evaluation changes

For changes to the [protected paths](../scripts/check_adversarial_review.py), record the implementation
and integration decisions, then ask three independent reviewers to challenge the evaluation, the policy
boundary and the release or deployment path. Have a separate skeptic write a small regression against
the public behavior. Include a positive control when practical.

Keep the regression in a dedicated `tests/test_*.py` file using only the standard library and existing
project interfaces. Avoid live credentials, real holdouts, expensive workloads and module-level outputs.
Save a [review record](../tests/reviews/c3883a7a22b3a948b2d1bea4fac044f552bb631e.json) in
`tests/reviews/<parent>.json`. Use the full first-parent SHA of the last commit that changes protected
behavior. For a fix being prepared on top of the current commit this is `git rev-parse HEAD`.

The pull request job runs the same test bytes in two separate Python processes. It requires a real
assertion failure on that parent and success on the proposed head. A skip, missing import, empty suite
or crash fails the check. A later change limited to documentation can reuse the same evidence.

Review the notes and test logic in the pull request. CI can replay the test and require distinct notes.
It cannot establish the independence of the reviewers or detect a test written to inspect the revision.
The job executes contributor code. Keep it on disposable, read-only runners without secrets or OIDC.
Never move it to `pull_request_target`.
