from dataclasses import dataclass

@dataclass
class ActiveTrade:
    symbol:           str   = ""
    instrument_token: int   = 0
    underlying:       str   = "NIFTY"
    option_type:      str   = ""      # CE or PE
    strike:           float = 0.0
    entry_price:      float = 0.0
    lot_size:         int   = 50
    lots:             int   = 1
    entry_time:       str   = ""
    target_pct:       float = 30.0
    sl_pct:           float = 20.0
    is_active:        bool  = False