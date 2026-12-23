-- Market conduct (V3-11.08). An open order's limit price, so that risk can refuse a new
-- order of the same account that would trade against it. NULL for an order without a
-- limit: a market order, or a stop that trades at the market once it is triggered.
ALTER TABLE reservations ADD COLUMN resting_price numeric CHECK (resting_price > 0);

-- The conduct checks count an account's orders in one instrument.
CREATE INDEX reservations_by_instrument
  ON reservations (tenant_id, account_id, instrument_id, created_at);
