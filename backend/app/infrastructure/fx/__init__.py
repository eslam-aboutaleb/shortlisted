"""Infrastructure: fx.

`build_fx_provider` (in `app/infrastructure/composition.py`) selects one
provider from `FXSettings`. The composition module owns the registry,
because the provider list is deployment configuration, and this package
only holds the providers themselves:

* `FrankfurterRateProvider` - the default. It needs no credential and
  publishes ECB reference rates, so `supports` answers from the API's
  own currency list. The ECB does not publish a reference rate for the
  Egyptian pound, so a deployment whose floors are in EGP must register
  an EGP-capable provider **ahead of** Frankfurter in
  `build_fx_provider`, or its EGP floors silently evaluate to
  `SALARY_UNKNOWN` and the salary comparison is skipped rather than
  answered wrongly.
* `FakeFXRateProvider` - the scripted double the unit tests use, with
  rates supplied by the caller.

No provider in this package holds a rate. A rate is always read from
the network and carries its own `rate_timestamp` and `source`, so the
salary policy can refuse a stale one instead of trusting a number this
repository chose.
"""
