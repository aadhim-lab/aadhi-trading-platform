-- What a decision needs to know of the futures and options an account has (ADR 0073): what
-- an option may be exercised at and which way, and what a position is a contract on. The
-- market data service states them; risk keeps them with the position and the reservation, so
-- that a decision asks for nothing more.
ALTER TABLE positions
  ADD COLUMN underlying_instrument_id text,
  ADD COLUMN option_type text CHECK (option_type IN ('CALL', 'PUT')),
  ADD COLUMN strike numeric CHECK (strike > 0);
ALTER TABLE reservations
  ADD COLUMN option_type text CHECK (option_type IN ('CALL', 'PUT')),
  ADD COLUMN strike numeric CHECK (strike > 0);
