# Review action items

From a security and correctness review on 2026-12-27. All ten findings are
fixed, with checks in the test suites. What's left can't be tested there;
delete this file when it's done.

- **Windows:** use a dataset below a folder like `José Á`, and log in on the
  web with a password that has an `é`.
- **DiskStation:** check that DSM's proxy passes on the headers of the `web`
  service, with the `curl` command in the [deployment guide](deployment.md#https).
