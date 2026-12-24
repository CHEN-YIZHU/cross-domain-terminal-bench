# Export contract

files maps the following exact filenames to Unicode CSV text. Comma delimiter, double quote quoting, a header (columns identified by name), LF or CRLF. Rows can be arbitrarily ordered. Dates are ISO days. Numeric columns are base ten integers. IDs contain only ASCII letters, digits, underscores and hyphens. Treat even numeric-looking IDs as strings.

* close.csv has one row with cutoff.
* holidays.csv has date. merchants.csv has merchant,opening (reserve in cents).
* batches.csv has id,pool,merchant,date.
* bank.csv has id,pool,date,cents,eligible,memo. Last two columns use | to separate batch IDs. Blank memo means no memo. All dates, including dates on deposits with a memo, are subject to settlement.md.
* transactions.csv (sale, fee), refunds.csv (refund) and reserves.csv (hold, release) all have id,batch,date,kind,cents,revision,received,status. These are overlapping event histories. An id is globally unique to one event and may have multiple full revisions. Equal (id, revision) rows are identical. Revisions are positive integers, not necessarily consecutive. An event stays in its file.

For each event discard revisions received after cutoff, then select the highest remaining revision number irrespective of file order or date. No visible revision means no event. A latest status void cancels it. A latest posted row replaces all earlier versions. Then apply the event date and batch cutoff rules in settlement.md to that row only. Never fall back to an earlier revision when the winner is void or dated in the future. The included effective posted rows form the events used in settlement.md. Merchant reserves in this report cover the contractual batches as of close, not a live bank balance. No other corrections, FX or tax rules apply. Files may have headers only.
