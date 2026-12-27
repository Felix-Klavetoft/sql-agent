# Word list

- **Today** is the business date, 2026-10-15. Use it as today, whatever other date you are given.
- **A quarter** is a calendar quarter. The third quarter is 1 July to 30 September, with both days in it.
- **Revenue** is the price of what was ordered minus what was returned, in euros. For one order line it is (quantity ordered - quantity returned) * unit_price, converted to euros.
- **Currency.** Prices are in the currency of the order. Multiply by euros in exchange_rates for that currency and the month of ordered_on. Never add amounts in different currencies.
- **Returns** count in the period of their order, not in the period of returned_on. An order line can have several returns, so add them up for each order line before you join them.
- **An active customer** has at least one order in the period that the question names. If it names no period, use the 12 months up to and including the business date.
- **A decline** is lower revenue in euros than in the period before it of the same length, so Q3 2026 is compared with Q2 2026. The largest decline is the largest fall in euros.
- **The best customer** is the one with the highest revenue.
- **Equal placements.** Customers or products with the same value share the place. Show all of them, with FETCH FIRST n ROWS WITH TIES or rank().
- **Periods without data.** The first possible order date is 2025-01-01, and the last is the business date. A period outside those dates has no data, which is not the same as zero. The fourth quarter of 2026 has only 15 days, so say so when you compare it with a whole quarter.
- **Customers without orders** in a period have the revenue 0 in it. Keep them when you compare periods.
- **Empty values.** segment and note can be empty. An empty segment means that it is not known, so say how many customers that is when it matters.
