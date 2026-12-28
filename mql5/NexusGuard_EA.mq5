//+------------------------------------------------------------------+
//|                                               NexusGuard_EA.mq5  |
//|   [NEXUS] Symbol-Agnostic FX Companion EA                        |
//|   4-Stage Profit Ratchet, FX Trailing Overrides, Option A Manual |
//|   Auto-Armor, Multi-Chart Screenshot Bridge & Ratchet Export     |
//+------------------------------------------------------------------+
#property copyright "Nexus Quant Desk"
#property link      ""
#property version   "1.00"
#property strict

#include <Trade\Trade.mqh>

input group "=== [NEXUS] FX Ratchet & Auto-Armor Configuration ==="
input int    InpAtrPeriod         = 14;   // Closed-Bar M15 ATR Period
input double InpFreeRunnerAtrMult = 1.5;  // Stage 4 Free-Runner ATR Multiplier
input double InpManualMaxLossPct  = 30.0; // Option A Auto-Armor Max Balance % (SL <= 0.0 only)
input int    InpTimerSeconds      = 1;    // Timer Loop Interval (Seconds)

struct TradeState
  {
   ulong    ticket;
   double   openPrice;
   double   initialTP;
   double   initialDist;
   double   floor75Price;
   bool     stage1Locked;     // 50% progress -> +25% of targetDist locked
   bool     stage2Locked;     // 75% progress -> +50% of targetDist locked
   bool     scaledOut90;      // 90% progress -> 50% partial close + +75% floor
   bool     isFreeRunner;     // Stage 4 Free-Runner active
   int      stageCode;        // 0=Initial, 1=+25%, 2=+50%, 3=+75% FreeRunner, 9=Override
   string   statusText;
   datetime lastErrorLogTime; // Spam-prevention cooldown on market-closed / invalid-stops
  };

struct TrailOverride
  {
   ulong  ticket;             // > 0 when ticket-scoped, 0 when symbol/all-scoped
   string scopeSymbol;        // "", _Symbol, canonical symbol, or "ALL"
   string mode;               // LOCK_BE, TRAIL_ATR, ATR, TRAIL_PIPS, PIPS, CLEAR_TRAIL, CLEAR
   double value;              // ATR multiplier or pip distance
  };

TradeState    g_tradeMemory[];
TrailOverride g_activeOverrides[];
CTrade        g_trade;
int           g_atrHandle = INVALID_HANDLE;

string g_pyStatus = "STANDBY";
double g_pyPoc    = 0.0;
double g_pyVwap   = 0.0;
double g_pyAtr    = 0.0;
string g_pyRole   = "NEXUS_MASTER";

//+------------------------------------------------------------------+
//| Symbol, Pip, Filling & Precision Helpers                         |
//+------------------------------------------------------------------+
string StripSymbolSuffix(string sym)
  {
   string s = sym;
   StringTrimLeft(s);
   StringTrimRight(s);
   int dotPos = StringFind(s, ".");
   if(dotPos > 0)
      s = StringSubstr(s, 0, dotPos);
   StringToUpper(s);
   return s;
  }

bool SymbolMatchesCurrent(string targetSym)
  {
   string raw = targetSym;
   StringTrimLeft(raw);
   StringTrimRight(raw);
   if(StringLen(raw) == 0)
      return false;

   string upperRaw = raw;
   StringToUpper(upperRaw);
   string upperCur = _Symbol;
   StringToUpper(upperCur);

   if(upperRaw == upperCur)
      return true;
   if(StripSymbolSuffix(raw) == StripSymbolSuffix(_Symbol))
      return true;
   return false;
  }

double GetPipSize()
  {
   return (_Digits == 3 || _Digits == 5) ? (10.0 * _Point) : _Point;
  }

double GetMinStopDistance()
  {
   long stopsLevelPts  = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL);
   long freezeLevelPts = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_FREEZE_LEVEL);
   return MathMax((double)stopsLevelPts, (double)freezeLevelPts) * _Point;
  }

ENUM_ORDER_TYPE_FILLING ResolveFillingMode()
  {
   long fillMask = SymbolInfoInteger(_Symbol, SYMBOL_FILLING_MODE);
   if((fillMask & 2) != 0)
      return ORDER_FILLING_IOC;
   if((fillMask & 1) != 0)
      return ORDER_FILLING_FOK;
   return ORDER_FILLING_RETURN;
  }

void ConfigureTradeFilling()
  {
   g_trade.SetTypeFilling(ResolveFillingMode());
  }

int GetVolumeStepDigits(double stepVol)
  {
   if(stepVol <= 0.0)
      return 2;
   int digits = 0;
   double v = stepVol;
   while(digits < 8 && MathAbs(v - MathRound(v)) > 1e-8)
     {
      v *= 10.0;
      digits++;
     }
   return digits;
  }

double QuantizeVolume(double rawVol)
  {
   double minVol  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxVol  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double stepVol = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(stepVol <= 0.0 || minVol <= 0.0)
      return 0.0;

   double floored = MathFloor((rawVol + 1e-12) / stepVol) * stepVol;
   if(floored < minVol)
      return 0.0;
   if(maxVol > 0.0 && floored > maxVol)
      floored = maxVol;

   int volDigits = GetVolumeStepDigits(stepVol);
   return NormalizeDouble(floored, volDigits);
  }

double GetClosedM15Atr()
  {
   if(g_atrHandle == INVALID_HANDLE)
      return 0.0;
   double buf[];
   ArraySetAsSeries(buf, true);
   if(CopyBuffer(g_atrHandle, 0, 1, 1, buf) > 0 && buf[0] > 0.0)
      return buf[0];
   return 0.0;
  }

bool IsTransientModifyError(uint retcode)
  {
   return (retcode == TRADE_RETCODE_MARKET_CLOSED ||
           retcode == TRADE_RETCODE_INVALID_STOPS ||
           retcode == TRADE_RETCODE_NO_CHANGES);
  }

//+------------------------------------------------------------------+
//| Lifecycle Handlers                                               |
//+------------------------------------------------------------------+
int OnInit()
  {
   ConfigureTradeFilling();
   g_atrHandle = iATR(_Symbol, PERIOD_M15, InpAtrPeriod);
   if(g_atrHandle == INVALID_HANDLE)
     {
      Print("[NEXUS] Failed to create closed-bar M15 ATR handle for ", _Symbol);
      return(INIT_FAILED);
     }
   EventSetTimer(MathMax(1, InpTimerSeconds));
   Print("[NEXUS] NexusGuard_EA Initialized on ", _Symbol,
         " | Digits=", _Digits,
         " | PipSize=", DoubleToString(GetPipSize(), _Digits),
         " | Filling=", EnumToString(ResolveFillingMode()));
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(g_atrHandle != INVALID_HANDLE)
     {
      IndicatorRelease(g_atrHandle);
      g_atrHandle = INVALID_HANDLE;
     }
   Comment("");
  }

void OnTick()
  {
   // Lightweight tick hook; main management & IPC run deterministically on OnTimer.
   ConfigureTradeFilling();
  }

void OnTimer()
  {
   ConfigureTradeFilling();
   ReadPythonHudState();
   ReadTrailingOverrides();
   CheckScreenshotCommand();
   CleanMemory();
   CheckAndApplyManualAutoArmor();
   ManagePositions();
   ExportRatchetStateToPython();
   RenderHUD();
  }

//+------------------------------------------------------------------+
//| Terminal MQL5\Files\ Sandbox IPC Readers                         |
//+------------------------------------------------------------------+
void ReadPythonHudState()
  {
   if(!FileIsExist("bot_hud_state.txt"))
      return;
   int h = FileOpen("bot_hud_state.txt", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
      return;
   string line = FileReadString(h);
   FileClose(h);

   string parts[];
   int cnt = StringSplit(line, ',', parts);
   if(cnt >= 4)
     {
      g_pyStatus = parts[0];
      g_pyPoc    = StringToDouble(parts[1]);
      g_pyVwap   = StringToDouble(parts[2]);
      g_pyAtr    = StringToDouble(parts[3]);
      if(cnt >= 5)
         g_pyRole = parts[4];
     }
  }

void ReadTrailingOverrides()
  {
   ArrayResize(g_activeOverrides, 0);
   if(!FileIsExist("trailing_overrides.csv"))
      return;

   int h = FileOpen("trailing_overrides.csv", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
      return;

   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(StringLen(line) < 3)
         continue;

      string parts[];
      int cnt = StringSplit(line, ',', parts);
      if(cnt < 2)
         continue;

      string keyStr  = parts[0];
      string modeStr = parts[1];
      double val     = (cnt >= 3) ? StringToDouble(parts[2]) : 0.0;

      StringTrimLeft(keyStr);
      StringTrimRight(keyStr);
      StringTrimLeft(modeStr);
      StringTrimRight(modeStr);
      StringToUpper(modeStr);

      ulong t_id = (ulong)StringToInteger(keyStr);
      bool isNumericTicket = (t_id > 0 && IntegerToString((long)t_id) == keyStr);

      string scopeSym = "";
      if(!isNumericTicket)
        {
         string keyUpper = keyStr;
         StringToUpper(keyUpper);
         if(keyUpper == "ALL" || SymbolMatchesCurrent(keyStr))
            scopeSym = keyUpper;
         else
            continue;
        }

      if(modeStr == "LOCK_BE" || modeStr == "CLEAR_TRAIL" || modeStr == "CLEAR" ||
         ((modeStr == "ATR" || modeStr == "TRAIL_ATR" || modeStr == "PIPS" || modeStr == "TRAIL_PIPS") && val > 0.0))
        {
         int sz = ArraySize(g_activeOverrides);
         ArrayResize(g_activeOverrides, sz + 1);
         g_activeOverrides[sz].ticket      = isNumericTicket ? t_id : 0;
         g_activeOverrides[sz].scopeSymbol = scopeSym;
         g_activeOverrides[sz].mode        = modeStr;
         g_activeOverrides[sz].value       = val;
        }
     }
   FileClose(h);
  }

int GetOverrideIndex(ulong ticket)
  {
   // 1. Exact ticket match takes priority
   for(int i = 0; i < ArraySize(g_activeOverrides); i++)
     {
      if(g_activeOverrides[i].ticket == ticket && ticket > 0)
         return i;
     }
   // 2. Symbol or canonical match
   for(int i = 0; i < ArraySize(g_activeOverrides); i++)
     {
      if(g_activeOverrides[i].ticket == 0 && SymbolMatchesCurrent(g_activeOverrides[i].scopeSymbol))
         return i;
     }
   // 3. Global ALL fallback
   for(int i = 0; i < ArraySize(g_activeOverrides); i++)
     {
      if(g_activeOverrides[i].ticket == 0 && g_activeOverrides[i].scopeSymbol == "ALL")
         return i;
     }
   return -1;
  }

//+------------------------------------------------------------------+
//| Per-Position Memory Lifecycle                                    |
//+------------------------------------------------------------------+
int GetMemoryIndex(ulong ticket, double openPrice, double tp, bool isBuy)
  {
   int size = ArraySize(g_tradeMemory);
   for(int i = 0; i < size; i++)
     {
      if(g_tradeMemory[i].ticket == ticket)
         return i;
     }

   double atr     = GetClosedM15Atr();
   double pipSize = GetPipSize();
   double dist    = (tp > 0.0) ? MathAbs(tp - openPrice) : 0.0;
   if(dist <= pipSize)
      dist = (atr > 0.0) ? (atr * 2.5) : (25.0 * pipSize);

   ArrayResize(g_tradeMemory, size + 1);
   g_tradeMemory[size].ticket           = ticket;
   g_tradeMemory[size].openPrice        = openPrice;
   g_tradeMemory[size].initialTP        = tp;
   g_tradeMemory[size].initialDist      = dist;
   g_tradeMemory[size].floor75Price     = isBuy ? NormalizeDouble(openPrice + (0.75 * dist), _Digits)
                                                : NormalizeDouble(openPrice - (0.75 * dist), _Digits);
   g_tradeMemory[size].stage1Locked     = false;
   g_tradeMemory[size].stage2Locked     = false;
   g_tradeMemory[size].scaledOut90      = false;
   g_tradeMemory[size].isFreeRunner     = false;
   g_tradeMemory[size].stageCode        = 0;
   g_tradeMemory[size].statusText       = "Stage 0: Initial Armor";
   g_tradeMemory[size].lastErrorLogTime = 0;
   return size;
  }

void CleanMemory()
  {
   int total = PositionsTotal();
   ulong openTickets[];
   ArrayResize(openTickets, 0);
   for(int i = 0; i < total; i++)
     {
      ulong tk = PositionGetTicket(i);
      if(tk > 0 && PositionSelectByTicket(tk) && PositionGetString(POSITION_SYMBOL) == _Symbol)
        {
         int sz = ArraySize(openTickets);
         ArrayResize(openTickets, sz + 1);
         openTickets[sz] = tk;
        }
     }

   TradeState kept[];
   ArrayResize(kept, 0);
   for(int i = 0; i < ArraySize(g_tradeMemory); i++)
     {
      bool found = false;
      for(int j = 0; j < ArraySize(openTickets); j++)
        {
         if(g_tradeMemory[i].ticket == openTickets[j])
           {
            found = true;
            break;
           }
        }
      if(found)
        {
         int k = ArraySize(kept);
         ArrayResize(kept, k + 1);
         kept[k] = g_tradeMemory[i];
        }
     }
   ArrayResize(g_tradeMemory, ArraySize(kept));
   for(int i = 0; i < ArraySize(kept); i++)
      g_tradeMemory[i] = kept[i];
  }

//+------------------------------------------------------------------+
//| Option A Manual Auto-Armor (Balance-Anchored, Non-Destructive)   |
//+------------------------------------------------------------------+
void CheckAndApplyManualAutoArmor()
  {
   // Option A Invariant:
   // 1. Anchor strictly to ACCOUNT_BALANCE (never live Equity).
   // 2. Act ONLY on Magic == 0 positions where curSL <= 0.0.
   //    Any existing manual SL > 0.0 is 100% preserved untouched.
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   if(balance <= 0.0)
      return;

   double tickValLoss = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE_LOSS);
   double tickVal     = (tickValLoss > 0.0) ? tickValLoss : SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double tickSize    = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(tickVal <= 0.0 || tickSize <= 0.0)
      return;

   double usdPerPriceUnitPerLot = tickVal / tickSize;
   if(usdPerPriceUnitPerLot <= 0.0)
      return;

   double maxLossUsd  = balance * (InpManualMaxLossPct / 100.0);
   double ask         = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid         = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   if(ask <= 0.0 || bid <= 0.0)
      return;

   double liveSpread  = MathMax(_Point, ask - bid);
   double pipSize     = GetPipSize();
   double atr         = GetClosedM15Atr();
   double minStopDist = GetMinStopDistance();
   double minBreath   = (atr > 0.0) ? MathMax(minStopDist + liveSpread, 1.0 * atr)
                                    : MathMax(minStopDist + liveSpread, 15.0 * pipSize);

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol)
         continue;
      if(PositionGetInteger(POSITION_MAGIC) != 0)
         continue;

      double curSL = PositionGetDouble(POSITION_SL);
      if(curSL > 0.0)
         continue;

      double vol   = PositionGetDouble(POSITION_VOLUME);
      double openP = PositionGetDouble(POSITION_PRICE_OPEN);
      double curTP = PositionGetDouble(POSITION_TP);
      bool   isBuy = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY);
      if(vol <= 0.0 || openP <= 0.0)
         continue;

      int memIdx = GetMemoryIndex(ticket, openP, curTP, isBuy);
      if(memIdx >= 0 && g_tradeMemory[memIdx].lastErrorLogTime > 0 &&
         (TimeCurrent() - g_tradeMemory[memIdx].lastErrorLogTime) < 60)
         continue;

      double maxSlDist = maxLossUsd / (vol * usdPerPriceUnitPerLot);
      if(maxSlDist < minStopDist + _Point)
         maxSlDist = minStopDist + (2.0 * pipSize);

      double capSL = isBuy ? NormalizeDouble(openP - maxSlDist, _Digits)
                           : NormalizeDouble(openP + maxSlDist, _Digits);

      double slDist   = MathMax(minBreath, (atr > 0.0) ? (1.25 * atr) : (20.0 * pipSize));
      double structSL = isBuy ? NormalizeDouble(openP - slDist - (2.0 * liveSpread), _Digits)
                              : NormalizeDouble(openP + slDist + (2.0 * liveSpread), _Digits);
      double finalSL  = isBuy ? MathMax(structSL, capSL) : MathMin(structSL, capSL);

      // Ensure finalSL respects live price + minStopDist
      if(isBuy && finalSL >= (bid - minStopDist))
         finalSL = NormalizeDouble(bid - MathMax(minStopDist + pipSize, liveSpread + pipSize), _Digits);
      if(!isBuy && finalSL <= (ask + minStopDist))
         finalSL = NormalizeDouble(ask + MathMax(minStopDist + pipSize, liveSpread + pipSize), _Digits);

      double finalTP = curTP;
      if(finalTP <= 0.0)
        {
         double riskDist = MathAbs(openP - finalSL);
         double tpDist   = MathMax(riskDist * 1.80, (atr > 0.0) ? (1.50 * atr) : (riskDist * 1.80));
         finalTP = isBuy ? NormalizeDouble(openP + tpDist, _Digits)
                         : NormalizeDouble(openP - tpDist, _Digits);
        }

      if(g_trade.PositionModify(ticket, finalSL, finalTP))
        {
         Print("[NEXUS] [MANUAL AUTO-ARMOR] Injected SL ", DoubleToString(finalSL, _Digits),
               " | TP ", DoubleToString(finalTP, _Digits),
               " on unprotected ", _Symbol, " Ticket #", ticket);
        }
      else
        {
         uint rc = g_trade.ResultRetcode();
         if(memIdx >= 0)
            g_tradeMemory[memIdx].lastErrorLogTime = TimeCurrent();
         if(!IsTransientModifyError(rc))
            Print("[NEXUS] [MANUAL AUTO-ARMOR] Modify notice on #", ticket, " retcode=", rc);
        }
     }
  }

//+------------------------------------------------------------------+
//| 4-Stage Profit Ratchet & FX Trailing Overrides                   |
//+------------------------------------------------------------------+
void ManagePositions()
  {
   double atr           = GetClosedM15Atr();
   double pipSize       = GetPipSize();
   double minStopDist   = GetMinStopDistance();
   double minModifyStep = MathMax(_Point, 0.5 * pipSize);
   double ask           = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid           = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double liveSpread    = (ask > bid) ? (ask - bid) : _Point;
   double beOffset      = MathMax(liveSpread + pipSize, minStopDist + _Point);

   for(int i = PositionsTotal() - 1; i >= 0; i--)
     {
      ulong ticket = PositionGetTicket(i);
      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol)
         continue;

      bool   isBuy     = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY);
      double openPrice = PositionGetDouble(POSITION_PRICE_OPEN);
      double curPrice  = PositionGetDouble(POSITION_PRICE_CURRENT);
      double curSL     = PositionGetDouble(POSITION_SL);
      double curTP     = PositionGetDouble(POSITION_TP);
      double vol       = PositionGetDouble(POSITION_VOLUME);
      ulong  posMagic  = (ulong)PositionGetInteger(POSITION_MAGIC);

      int idx = GetMemoryIndex(ticket, openPrice, curTP, isBuy);
      if(idx < 0)
         continue;

      int ovIdx = GetOverrideIndex(ticket);
      if(ovIdx >= 0)
        {
         string mode = g_activeOverrides[ovIdx].mode;
         double val  = g_activeOverrides[ovIdx].value;

         if(mode == "CLEAR_TRAIL" || mode == "CLEAR")
           {
            // Fall through to normal 4-stage Profit Ratchet
           }
         else if(mode == "LOCK_BE")
           {
            double beSL = isBuy ? NormalizeDouble(openPrice + beOffset, _Digits)
                                : NormalizeDouble(openPrice - beOffset, _Digits);
            bool canLock = isBuy
               ? (beSL > curSL + minModifyStep && beSL < (curPrice - minStopDist))
               : ((curSL <= 0.0 || beSL < curSL - minModifyStep) && beSL > (curPrice + minStopDist));

            g_tradeMemory[idx].stageCode  = 9;
            g_tradeMemory[idx].statusText = "Override: LOCK_BE (" + DoubleToString(beSL, _Digits) + ")";
            if(canLock)
               g_trade.PositionModify(ticket, beSL, curTP);
            continue;
           }
         else
           {
            double trailDist = 0.0;
            if(mode == "ATR" || mode == "TRAIL_ATR")
              {
               if(atr <= 0.0)
                  continue;
               trailDist = atr * val;
              }
            else if(mode == "PIPS" || mode == "TRAIL_PIPS")
              {
               trailDist = val * pipSize;
              }

            if(trailDist < minStopDist + _Point)
               trailDist = minStopDist + _Point;

            double newSL = isBuy ? NormalizeDouble(curPrice - trailDist, _Digits)
                                 : NormalizeDouble(curPrice + trailDist, _Digits);

            bool isBetter = isBuy
               ? (newSL > curSL + minModifyStep && newSL < (curPrice - minStopDist))
               : ((curSL <= 0.0 || newSL < curSL - minModifyStep) && newSL > (curPrice + minStopDist));

            g_tradeMemory[idx].stageCode  = 9;
            g_tradeMemory[idx].statusText = "Override " + mode + " " + DoubleToString(val, 2) +
                                            " (" + DoubleToString(trailDist, _Digits) + ")";
            if(isBetter)
               g_trade.PositionModify(ticket, newSL, curTP);
            continue;
           }
        }

      double targetDist = g_tradeMemory[idx].initialDist;
      if(targetDist <= 0.0)
         continue;

      double profitDist = isBuy ? (curPrice - openPrice) : (openPrice - curPrice);
      double progress   = profitDist / targetDist;

      // STAGE 1 (50% Progress -> Lock +25% of targetDist, minimum FX BE offset)
      if(progress >= 0.50 && !g_tradeMemory[idx].stage1Locked)
        {
         double lockOffset1 = MathMax(0.25 * targetDist, beOffset);
         double lock25 = isBuy ? NormalizeDouble(openPrice + lockOffset1, _Digits)
                               : NormalizeDouble(openPrice - lockOffset1, _Digits);
         bool improve1 = isBuy
            ? (lock25 > curSL + minModifyStep && lock25 < (curPrice - minStopDist))
            : ((curSL <= 0.0 || lock25 < curSL - minModifyStep) && lock25 > (curPrice + minStopDist));
         if(improve1 && g_trade.PositionModify(ticket, lock25, curTP))
            curSL = lock25;
         g_tradeMemory[idx].stage1Locked = true;
         g_tradeMemory[idx].stageCode    = 1;
         g_tradeMemory[idx].statusText   = "Stage 1: +25% Locked (50% Hit)";
        }

      // STAGE 2 (75% Progress -> Lock +50% of targetDist)
      if(progress >= 0.75 && !g_tradeMemory[idx].stage2Locked)
        {
         double lock50 = isBuy ? NormalizeDouble(openPrice + (0.50 * targetDist), _Digits)
                               : NormalizeDouble(openPrice - (0.50 * targetDist), _Digits);
         bool improve2 = isBuy
            ? (lock50 > curSL + minModifyStep && lock50 < (curPrice - minStopDist))
            : ((curSL <= 0.0 || lock50 < curSL - minModifyStep) && lock50 > (curPrice + minStopDist));
         if(improve2 && g_trade.PositionModify(ticket, lock50, curTP))
            curSL = lock50;
         g_tradeMemory[idx].stage2Locked = true;
         g_tradeMemory[idx].stageCode    = 2;
         g_tradeMemory[idx].statusText   = "Stage 2: +50% Locked (75% Hit)";
        }

      // STAGE 3 & 4 (90% Progress -> Scale out 50%, lock +75% floor, remove TP, ATR Free-Runner)
      if(progress >= 0.90 && !g_tradeMemory[idx].scaledOut90)
        {
         double minVol  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
         double halfVol = QuantizeVolume(vol * 0.50);

         if(halfVol >= minVol && (vol - halfVol) >= (minVol - 1e-8))
           {
            g_trade.SetExpertMagicNumber(posMagic);
            if(g_trade.PositionClosePartial(ticket, halfVol))
               Print("[NEXUS] [Ratchet 90%] Scaled out 50% (", halfVol, " lots) on ", _Symbol, " #", ticket);
           }

         double lock75 = g_tradeMemory[idx].floor75Price;
         double targetFloorSL = isBuy ? MathMax(curSL, lock75)
                                      : ((curSL <= 0.0) ? lock75 : MathMin(curSL, lock75));
         if(g_trade.PositionModify(ticket, targetFloorSL, 0.0))
           {
            curSL = targetFloorSL;
            curTP = 0.0;
           }
         g_tradeMemory[idx].scaledOut90  = true;
         g_tradeMemory[idx].isFreeRunner = true;
         g_tradeMemory[idx].stageCode    = 3;
         g_tradeMemory[idx].statusText   = StringFormat("Stage 4: Free-Runner (+75%% Floor, %.1fx ATR)", InpFreeRunnerAtrMult);
        }

      if(g_tradeMemory[idx].isFreeRunner && atr > 0.0)
        {
         double atrTrail  = MathMax(atr * InpFreeRunnerAtrMult, minStopDist + _Point);
         double rawTrail  = isBuy ? NormalizeDouble(curPrice - atrTrail, _Digits)
                                  : NormalizeDouble(curPrice + atrTrail, _Digits);
         double clampedSL = isBuy ? MathMax(rawTrail, g_tradeMemory[idx].floor75Price)
                                  : MathMin(rawTrail, g_tradeMemory[idx].floor75Price);

         bool improve4 = isBuy
            ? (clampedSL > curSL + minModifyStep && clampedSL < (curPrice - minStopDist))
            : ((curSL <= 0.0 || clampedSL < curSL - minModifyStep) && clampedSL > (curPrice + minStopDist));
         if(improve4 || curTP > 0.0)
            g_trade.PositionModify(ticket, improve4 ? clampedSL : curSL, 0.0);
        }
     }
  }

//+------------------------------------------------------------------+
//| Multi-Chart-Safe Ratchet State Export (MQL5\Files\)              |
//+------------------------------------------------------------------+
bool IsTicketOpenOnOtherSymbol(ulong ticket)
  {
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong tk = PositionGetTicket(i);
      if(tk == ticket && PositionSelectByTicket(tk))
        {
         if(PositionGetString(POSITION_SYMBOL) != _Symbol)
            return true;
        }
     }
   return false;
  }

void ExportRatchetStateToPython()
  {
   string canon = StripSymbolSuffix(_Symbol);

   // 1. Authoritative per-symbol file (zero cross-chart contention)
   string symFile = "nexus_ratchet_" + canon + ".csv";
   int hs = FileOpen(symFile, FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(hs != INVALID_HANDLE)
     {
      for(int i = 0; i < ArraySize(g_tradeMemory); i++)
        {
         string row = StringFormat("%I64u,%d,%s\n",
                                   g_tradeMemory[i].ticket,
                                   g_tradeMemory[i].stageCode,
                                   g_tradeMemory[i].statusText);
         FileWriteString(hs, row);
        }
      FileClose(hs);
     }

   // 2. Shared ratchet_state.csv via read-merge-write with retry/backoff
   string tmpFile = "ratchet_state.tmp." + canon;
   for(int attempt = 1; attempt <= 5; attempt++)
     {
      string preservedRows[];
      ArrayResize(preservedRows, 0);

      if(FileIsExist("ratchet_state.csv"))
        {
         int hr = FileOpen("ratchet_state.csv", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
         if(hr == INVALID_HANDLE)
           {
            Sleep(25 * attempt);
            continue;
           }
         while(!FileIsEnding(hr))
           {
            string line = FileReadString(hr);
            StringTrimLeft(line);
            StringTrimRight(line);
            if(StringLen(line) < 3)
               continue;
            string parts[];
            if(StringSplit(line, ',', parts) >= 3)
              {
               ulong tk = (ulong)StringToInteger(parts[0]);
               if(tk > 0 && IsTicketOpenOnOtherSymbol(tk))
                 {
                  int sz = ArraySize(preservedRows);
                  ArrayResize(preservedRows, sz + 1);
                  preservedRows[sz] = line;
                 }
              }
           }
         FileClose(hr);
        }

      int hw = FileOpen(tmpFile, FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
      if(hw == INVALID_HANDLE)
        {
         Sleep(25 * attempt);
         continue;
        }

      for(int i = 0; i < ArraySize(preservedRows); i++)
         FileWriteString(hw, preservedRows[i] + "\n");
      for(int i = 0; i < ArraySize(g_tradeMemory); i++)
        {
         string row = StringFormat("%I64u,%d,%s\n",
                                   g_tradeMemory[i].ticket,
                                   g_tradeMemory[i].stageCode,
                                   g_tradeMemory[i].statusText);
         FileWriteString(hw, row);
        }
      FileClose(hw);

      if(FileMove(tmpFile, 0, "ratchet_state.csv", FILE_REWRITE))
         return;

      // Fallback direct write if atomic rename was briefly contended
      int hd = FileOpen("ratchet_state.csv", FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
      if(hd != INVALID_HANDLE)
        {
         for(int i = 0; i < ArraySize(preservedRows); i++)
            FileWriteString(hd, preservedRows[i] + "\n");
         for(int i = 0; i < ArraySize(g_tradeMemory); i++)
           {
            string row = StringFormat("%I64u,%d,%s\n",
                                      g_tradeMemory[i].ticket,
                                      g_tradeMemory[i].stageCode,
                                      g_tradeMemory[i].statusText);
            FileWriteString(hd, row);
           }
         FileClose(hd);
         FileDelete(tmpFile);
         return;
        }
      Sleep(25 * attempt);
     }
  }

//+------------------------------------------------------------------+
//| Multi-Chart Screenshot Bridge (cmd_screenshot.txt -> Dual PNG)   |
//+------------------------------------------------------------------+
void CheckScreenshotCommand()
  {
   if(!FileIsExist("cmd_screenshot.txt"))
      return;

   int handle = FileOpen("cmd_screenshot.txt", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(handle == INVALID_HANDLE)
      return;

   string data = FileReadString(handle);
   FileClose(handle);

   StringTrimLeft(data);
   StringTrimRight(data);
   if(StringLen(data) == 0)
      return;

   string parts[];
   int count = StringSplit(data, ',', parts);
   if(count < 2)
      return;

   string targetSym = (count >= 5) ? parts[4] : "";
   StringTrimLeft(targetSym);
   StringTrimRight(targetSym);

   // Multi-chart safety: ONLY the chart matching field 5 consumes/deletes cmd_screenshot.txt
   if(StringLen(targetSym) > 0 && !SymbolMatchesCurrent(targetSym))
      return;

   FileDelete("cmd_screenshot.txt");

   double pdh  = StringToDouble(parts[0]);
   double pdl  = StringToDouble(parts[1]);
   string tier = (count >= 3) ? parts[2] : "NEXUS";
   double poc  = (count >= 4) ? StringToDouble(parts[3]) : g_pyPoc;

   StringTrimLeft(tier);
   StringTrimRight(tier);
   StringToUpper(tier);

   ENUM_TIMEFRAMES targetTF = (tier == "MACRO") ? PERIOD_H4 : PERIOD_M15;
   if(ChartPeriod(0) != targetTF)
     {
      ChartSetSymbolPeriod(0, _Symbol, targetTF);
      Sleep(400);
     }

   if(pdh > 0.0)
     {
      double pdhNorm = NormalizeDouble(pdh, _Digits);
      ObjectDelete(0, "NEXUS_PDH");
      ObjectCreate(0, "NEXUS_PDH", OBJ_HLINE, 0, 0, pdhNorm);
      ObjectSetInteger(0, "NEXUS_PDH", OBJPROP_COLOR, clrRed);
      ObjectSetInteger(0, "NEXUS_PDH", OBJPROP_STYLE, STYLE_SOLID);
      ObjectSetInteger(0, "NEXUS_PDH", OBJPROP_WIDTH, 2);
     }
   if(pdl > 0.0)
     {
      double pdlNorm = NormalizeDouble(pdl, _Digits);
      ObjectDelete(0, "NEXUS_PDL");
      ObjectCreate(0, "NEXUS_PDL", OBJ_HLINE, 0, 0, pdlNorm);
      ObjectSetInteger(0, "NEXUS_PDL", OBJPROP_COLOR, clrLime);
      ObjectSetInteger(0, "NEXUS_PDL", OBJPROP_STYLE, STYLE_SOLID);
      ObjectSetInteger(0, "NEXUS_PDL", OBJPROP_WIDTH, 2);
     }
   if(poc > 0.0)
     {
      double pocNorm = NormalizeDouble(poc, _Digits);
      ObjectDelete(0, "NEXUS_POC");
      ObjectCreate(0, "NEXUS_POC", OBJ_HLINE, 0, 0, pocNorm);
      ObjectSetInteger(0, "NEXUS_POC", OBJPROP_COLOR, clrGold);
      ObjectSetInteger(0, "NEXUS_POC", OBJPROP_STYLE, STYLE_DASH);
      ObjectSetInteger(0, "NEXUS_POC", OBJPROP_WIDTH, 2);
     }
   ChartRedraw(0);

   string canon   = StripSymbolSuffix(_Symbol);
   string symImg  = "chart_sync_" + canon + ".png";
   string mainImg = "chart_sync.png";

   if(FileIsExist(symImg))
      FileDelete(symImg);
   if(FileIsExist(mainImg))
      FileDelete(mainImg);

   ChartScreenShot(0, symImg, 1280, 720, ALIGN_RIGHT);
   ChartScreenShot(0, mainImg, 1280, 720, ALIGN_RIGHT);
  }

//+------------------------------------------------------------------+
//| Lightweight [NEXUS] Chart HUD (Exact Broker Digits, Zero '$')    |
//+------------------------------------------------------------------+
void RenderHUD()
  {
   double atr = GetClosedM15Atr();
   int symPositions = 0;
   for(int i = 0; i < PositionsTotal(); i++)
     {
      ulong tk = PositionGetTicket(i);
      if(tk > 0 && PositionSelectByTicket(tk) && PositionGetString(POSITION_SYMBOL) == _Symbol)
         symPositions++;
     }

   string hud =
      "[NEXUS] NexusGuard EA (" + _Symbol + " | " + g_pyRole + ")\n" +
      "- Engine: " + g_pyStatus + " | M15 ATR: " + DoubleToString(atr, _Digits) + "\n" +
      "- Intraday POC: " + DoubleToString(g_pyPoc, _Digits) + " | VWAP: " + DoubleToString(g_pyVwap, _Digits) + "\n" +
      "- Symbol Positions: " + IntegerToString(symPositions) + " | Overrides: " + IntegerToString(ArraySize(g_activeOverrides)) + "\n" +
      "- Ratchet: 50%->+25% | 75%->+50% | 90%->+75% Floor + " + DoubleToString(InpFreeRunnerAtrMult, 1) + "x ATR";
   Comment(hud);
  }
