# Windows event log fixtures

Copied from the `samples/mta` folder of the `evtx` 0.18.0 source distribution
(pyevtx-rs, MIT / Apache-2.0, https://github.com/omerbenamram/evtx):

- `system-sample.evtx`: 80 `System` records (records 164 to 243 of evtx's
  `samples/system.evtx`) from 27 providers.
- `classic.evtx` with `LocaleMetaData/classic_1033.MTA`: four `Application`
  events exported from Event Viewer *with display information*, so each record
  has its rendered message.
