//+------------------------------------------------------------------+
//|                                          PositionManager_V10.mq5 |
//|   MT5 Unified Sniper v10.5 — High-Payoff 4-Stage Ratchet, Trail, |
//|   Option A Manual Auto-Armor, Screenshot Bridge & Live Sync      |
//+------------------------------------------------------------------+
#property copyright "MT5 Unified Sniper v10.5"
#property link      ""
#property version   "10.50"
#property strict

#include <Trade\Trade.mqh>

enum ENUM_NODE_ROLE
  {
   ROLE_SENDER_MASTER  = 0, // SENDER_MASTER (Port 8022)
   ROLE_RECEIVER_SLAVE = 1  // RECEIVER_SLAVE (Port 8013)
  };

input group "=== Node & Ratchet Configuration (v10.5) ==="
input ENUM_NODE_ROLE InpNodeRole          = ROLE_SENDER_MASTER; // Active Node Role
input int            InpAtrPeriod         = 14;                 // M15 ATR Period
input double         InpFreeRunnerAtrMult = 1.5;                // Stage 4 Free-Runner ATR Multiplier (1.5x M15 ATR)
input double         InpManualMaxLossPct  = 30.0;               // Initial Auto-Armor Max Balance % (Only when SL == 0)
input int            InpTimerSeconds      = 1;                  // Timer Loop Interval (Seconds)

struct TradeState
  {
   ulong  ticket;
   double openPrice;
   double initialTP;
   double initialDist;
   double floor75Price;
   bool   stage1Locked;     // 50% progress -> +25% of targetDist locked
   bool   stage2Locked;     // 75% progress -> +50% of targetDist locked
   bool   scaledOut90;      // 90% progress -> 50% partial close + +75% floor
   bool   isFreeRunner;     // Stage 4 1.5x ATR Free-Runner active
   int    stageCode;        // 0=Initial, 1=+25% Lock, 2=+50% Lock, 3=+75% FreeRunner, 9=Dashboard Override
   string statusText;
  };

struct TrailOverride
  {
   ulong  ticket;
   string mode;             // "ATR" or "PIPS"
   double value;            // e.g. 0.75, 1.0, 1.5 (ATR) or 25, 30, 50 (Pips)
  };

TradeState    tradeMemory[];
TrailOverride activeOverrides[];
CTrade        trade;
int           atrHandle;

string g_pyStatus   = "ACTIVE";
double g_pyPoc      = 0.0;
double g_pyVwap     = 0.0;
double g_pyAtr      = 6.0;
string g_pyRole     = "MASTER";

int OnInit()
  {
   trade.SetTypeFillingBySymbol(_Symbol);
   atrHandle = iATR(_Symbol, PERIOD_M15, InpAtrPeriod);
   if(atrHandle == INVALID_HANDLE)
     {
      Print("❌ [v10.5] Failed to create M15 ATR handle.");
      return(INIT_FAILED);
     }
   EventSetTimer(InpTimerSeconds);
   Print("✅ PositionManager_V10.mq5 (v10.5 High-Payoff Ratchet + Option A) Initialized. Role=", EnumToString(InpNodeRole));
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   if(atrHandle != INVALID_HANDLE)
      IndicatorRelease(atrHandle);
   Comment("");
  }

void OnTimer()
  {
   trade.SetTypeFillingBySymbol(_Symbol);
   ReadPythonHudState();
   ReadTrailingOverrides();
   CheckScreenshotCommand();
   CleanMemory();
   CheckAndApplyManualAutoArmor();
   ManagePositions();
   ExportRatchetStateToPython();
   RenderHUD();
  }

double GetM15Atr()
  {
   double buf[];
   ArraySetAsSeries(buf, true);
   if(CopyBuffer(atrHandle, 0, 1, 1, buf) > 0 && buf[0] > 0.0)
      return buf[0];
   return (g_pyAtr > 0.0) ? g_pyAtr : 6.0;
  }

void ReadPythonHudState()
  {
   if(!FileIsExist("bot_hud_state.txt"))
      return;
   int h = FileOpen("bot_hud_state.txt", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h != INVALID_HANDLE)
     {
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
  }

void ReadTrailingOverrides()
  {
   ArrayResize(activeOverrides, 0);
   if(!FileIsExist("trailing_overrides.csv"))
      return;

   int h = FileOpen("trailing_overrides.csv", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
      return;

   while(!FileIsEnding(h))
     {
      string line = FileReadString(h);
      if(StringLen(line) < 3)
         continue;
      string parts[];
      if(StringSplit(line, ',', parts) >= 3)
        {
         ulong t_id = (ulong)StringToInteger(parts[0]);
         string m_str = parts[1];
         double val = StringToDouble(parts[2]);
         if(t_id > 0 && val > 0.0)
           {
            int sz = ArraySize(activeOverrides);
            ArrayResize(activeOverrides, sz + 1);
            activeOverrides[sz].ticket = t_id;
            activeOverrides[sz].mode   = m_str;
            activeOverrides[sz].value  = val;
           }
        }
     }
   FileClose(h);
  }

int GetOverrideIndex(ulong ticket)
  {
   for(int i = 0; i < ArraySize(activeOverrides); i++)
     {
      if(activeOverrides[i].ticket == ticket)
         return i;
     }
   return -1;
  }

int GetMemoryIndex(ulong ticket, double openPrice, double tp, bool isBuy)
  {
   int size = ArraySize(tradeMemory);
   for(int i = 0; i < size; i++)
     {
      if(tradeMemory[i].ticket == ticket)
         return i;
     }

   double dist = (tp > 0.0) ? MathAbs(tp - openPrice) : (GetM15Atr() * 2.5);
   if(dist <= 0.10)
      dist = 6.0;

   ArrayResize(tradeMemory, size + 1);
   tradeMemory[size].ticket        = ticket;
   tradeMemory[size].openPrice     = openPrice;
   tradeMemory[size].initialTP     = tp;
   tradeMemory[size].initialDist   = dist;
   tradeMemory[size].floor75Price  = isBuy ? NormalizeDouble(openPrice + (0.75 * dist), _Digits)
                                           : NormalizeDouble(openPrice - (0.75 * dist), _Digits);
   tradeMemory[size].stage1Locked  = false;
   tradeMemory[size].stage2Locked  = false;
   tradeMemory[size].scaledOut90   = false;
   tradeMemory[size].isFreeRunner  = false;
   tradeMemory[size].stageCode     = 0;
   tradeMemory[size].statusText    = "Stage 0: Initial Armor";
   return size;
  }

void CleanMemory()
  {
   int total = PositionsTotal();
   ulong openTickets[];
   ArrayResize(openTickets, total);
   for(int i = 0; i < total; i++)
      openTickets[i] = PositionGetTicket(i);

   TradeState kept[];
   for(int i = 0; i < ArraySize(tradeMemory); i++)
     {
      bool found = false;
      for(int j = 0; j < total; j++)
        {
         if(tradeMemory[i].ticket == openTickets[j])
           {
            found = true;
            break;
           }
        }
      if(found)
        {
         int k = ArraySize(kept);
         ArrayResize(kept, k + 1);
         kept[k] = tradeMemory[i];
        }
     }
   ArrayResize(tradeMemory, ArraySize(kept));
   for(int i = 0; i < ArraySize(kept); i++)
      tradeMemory[i] = kept[i];
  }

void CheckAndApplyManualAutoArmor()
  {
   // v10.5 OPTION A:
   // 1. Anchor strictly to fixed ACCOUNT_BALANCE (never shrinking live Equity).
   // 2. If a manual position ALREADY has curSL > 0.0, 100% RESPECT IT:
   //    Never force-close at market and never overwrite or drag the user's SL closer!
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   if(balance <= 0.0)
      return;

   double maxLossUsd = balance * (InpManualMaxLossPct / 100.0);
   double tickVal    = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double tickSize   = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double usdPerDollarPerLot = (tickVal > 0.0 && tickSize > 0.0) ? (tickVal / tickSize) : SymbolInfoDouble(_Symbol, SYMBOL_TRADE_CONTRACT_SIZE);
   if(usdPerDollarPerLot <= 0.0)
      usdPerDollarPerLot = 1.0;

   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double spread = MathMax(0.10, ask - bid);
   double atr = GetM15Atr();
   double minBreath = MathMax(5.00, 0.85 * atr);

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

      double maxSlDist = (vol * usdPerDollarPerLot > 0.0) ? (maxLossUsd / (vol * usdPerDollarPerLot)) : 15.0;
      double capSL     = isBuy ? NormalizeDouble(openP - maxSlDist, _Digits)
                               : NormalizeDouble(openP + maxSlDist, _Digits);

      double refLevel = (g_pyPoc > 0.0) ? g_pyPoc : openP;
      double rawSL    = openP;
      if(isBuy)
        {
         if(refLevel > 0.0 && refLevel <= (openP - minBreath))
            rawSL = refLevel;
         else
            rawSL = openP - MathMax(minBreath, 1.10 * atr);
        }
      else
        {
         if(refLevel >= (openP + minBreath))
            rawSL = refLevel;
         else
            rawSL = openP + MathMax(minBreath, 1.10 * atr);
        }

      double structSL = isBuy ? NormalizeDouble(rawSL - (2.0 * spread), _Digits)
                              : NormalizeDouble(rawSL + (2.0 * spread), _Digits);
      double finalSL  = isBuy ? MathMax(structSL, capSL) : MathMin(structSL, capSL);

      double finalTP  = curTP;
      if(finalTP <= 0.0)
        {
         double riskDist = MathAbs(openP - finalSL);
         double tpDist   = MathMax(riskDist * 1.80, 1.50 * atr);
         finalTP = isBuy ? NormalizeDouble(openP + tpDist, _Digits)
                         : NormalizeDouble(openP - tpDist, _Digits);
        }

      trade.PositionModify(ticket, finalSL, finalTP);
      Print("🛡️ [v10.5 MANUAL AUTO-ARMOR] Injected initial SL $", DoubleToString(finalSL, 2), " | TP $", DoubleToString(finalTP, 2), " on unprotected Ticket #", ticket);
     }
  }

void ManagePositions()
  {
   double atr = GetM15Atr();
   int stopsLevelPts = (int)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL);
   double minStopDist = MathMax(stopsLevelPts * _Point, 0.25);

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
         string mode = activeOverrides[ovIdx].mode;
         double val  = activeOverrides[ovIdx].value;
         double trailDist = (mode == "ATR") ? (atr * val) : (val * 0.10);
         if(trailDist < minStopDist)
            trailDist = minStopDist;

         double newSL = isBuy ? NormalizeDouble(curPrice - trailDist, _Digits)
                              : NormalizeDouble(curPrice + trailDist, _Digits);

         bool isBetter = isBuy ? (newSL > curSL + (_Point * 5) && newSL < curPrice - minStopDist)
                               : ((curSL == 0.0 || newSL < curSL - (_Point * 5)) && newSL > curPrice + minStopDist);

         tradeMemory[idx].stageCode  = 9;
         tradeMemory[idx].statusText = StringFormat("Override Trail: %s %.2f ($%.2f)", mode, val, trailDist);

         if(isBetter)
            trade.PositionModify(ticket, newSL, curTP);
         continue;
        }

      double targetDist = tradeMemory[idx].initialDist;
      if(targetDist <= 0.0)
         continue;

      double profitDist = isBuy ? (curPrice - openPrice) : (openPrice - curPrice);
      double progress   = profitDist / targetDist;

      // STAGE 1 (50% Progress -> Lock +25% of targetDist)
      if(progress >= 0.50 && !tradeMemory[idx].stage1Locked)
        {
         double lock25 = isBuy ? NormalizeDouble(openPrice + (0.25 * targetDist), _Digits)
                               : NormalizeDouble(openPrice - (0.25 * targetDist), _Digits);
         bool improve1 = isBuy ? (lock25 > curSL && lock25 < curPrice - minStopDist)
                               : ((curSL == 0.0 || lock25 < curSL) && lock25 > curPrice + minStopDist);
         if(improve1 && trade.PositionModify(ticket, lock25, curTP))
            curSL = lock25;
         tradeMemory[idx].stage1Locked = true;
         tradeMemory[idx].stageCode    = 1;
         tradeMemory[idx].statusText   = "Stage 1: +25% Locked (50% Hit)";
        }

      // STAGE 2 (75% Progress -> Lock +50% of targetDist)
      if(progress >= 0.75 && !tradeMemory[idx].stage2Locked)
        {
         double lock50 = isBuy ? NormalizeDouble(openPrice + (0.50 * targetDist), _Digits)
                               : NormalizeDouble(openPrice - (0.50 * targetDist), _Digits);
         bool improve2 = isBuy ? (lock50 > curSL && lock50 < curPrice - minStopDist)
                               : ((curSL == 0.0 || lock50 < curSL) && lock50 > curPrice + minStopDist);
         if(improve2 && trade.PositionModify(ticket, lock50, curTP))
            curSL = lock50;
         tradeMemory[idx].stage2Locked = true;
         tradeMemory[idx].stageCode    = 2;
         tradeMemory[idx].statusText   = "Stage 2: +50% Locked (75% Hit)";
        }

      // STAGE 3 & 4 (90% Progress -> Scale out 50%, lock +75% floor, remove TP, 1.5x ATR Free-Runner)
      if(progress >= 0.90 && !tradeMemory[idx].scaledOut90)
        {
         double minVol  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
         double stepVol = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
         double halfVol = MathFloor((vol * 0.50) / stepVol) * stepVol;

         if(halfVol >= minVol && (vol - halfVol) >= minVol)
           {
            trade.SetExpertMagicNumber(posMagic);
            if(trade.PositionClosePartial(ticket, NormalizeDouble(halfVol, 2)))
               Print("💰 [Ratchet 90%] Scaled out 50% (", halfVol, " lots) on Ticket #", ticket);
           }

         double lock75 = tradeMemory[idx].floor75Price;
         double targetFloorSL = isBuy ? MathMax(curSL, lock75)
                                      : ((curSL == 0.0) ? lock75 : MathMin(curSL, lock75));
         if(trade.PositionModify(ticket, targetFloorSL, 0.0))
           {
            curSL = targetFloorSL;
            curTP = 0.0;
           }
         tradeMemory[idx].scaledOut90  = true;
         tradeMemory[idx].isFreeRunner = true;
         tradeMemory[idx].stageCode    = 3;
         tradeMemory[idx].statusText   = StringFormat("Stage 4: Free-Runner (+75%% Floor, %.1fx ATR)", InpFreeRunnerAtrMult);
        }

      if(tradeMemory[idx].isFreeRunner)
        {
         double atrTrail = atr * InpFreeRunnerAtrMult;
         double rawTrail = isBuy ? NormalizeDouble(curPrice - atrTrail, _Digits)
                                 : NormalizeDouble(curPrice + atrTrail, _Digits);
         double clampedSL = isBuy ? MathMax(rawTrail, tradeMemory[idx].floor75Price)
                                  : MathMin(rawTrail, tradeMemory[idx].floor75Price);

         bool improve4 = isBuy ? (clampedSL > curSL + (_Point * 5) && clampedSL < curPrice - minStopDist)
                               : ((curSL == 0.0 || clampedSL < curSL - (_Point * 5)) && clampedSL > curPrice + minStopDist);
         if(improve4 || curTP > 0.0)
            trade.PositionModify(ticket, improve4 ? clampedSL : curSL, 0.0);
        }
     }
  }

void ExportRatchetStateToPython()
  {
   int h = FileOpen("ratchet_state.csv", FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(h == INVALID_HANDLE)
      return;
   for(int i = 0; i < ArraySize(tradeMemory); i++)
     {
      string row = StringFormat("%I64u,%d,%s\r\n",
                                tradeMemory[i].ticket,
                                tradeMemory[i].stageCode,
                                tradeMemory[i].statusText);
      FileWriteString(h, row);
     }
   FileClose(h);
  }

void CheckScreenshotCommand()
  {
   if(!FileIsExist("cmd_screenshot.txt"))
      return;

   int handle = FileOpen("cmd_screenshot.txt", FILE_READ|FILE_TXT|FILE_ANSI|FILE_SHARE_READ|FILE_SHARE_WRITE);
   if(handle == INVALID_HANDLE)
      return;

   string data = FileReadString(handle);
   FileClose(handle);
   FileDelete("cmd_screenshot.txt");

   string parts[];
   int count = StringSplit(data, ',', parts);
   if(count >= 2)
     {
      double pdh  = StringToDouble(parts[0]);
      double pdl  = StringToDouble(parts[1]);
      string tier = (count >= 3) ? parts[2] : "SNIPER";
      double poc  = (count >= 4) ? StringToDouble(parts[3]) : g_pyPoc;

      ENUM_TIMEFRAMES targetTF = (tier == "MACRO") ? PERIOD_H4 : PERIOD_M15;
      if(ChartPeriod(0) != targetTF)
        {
         ChartSetSymbolPeriod(0, _Symbol, targetTF);
         Sleep(500);
        }

      if(pdh > 0.0)
        {
         ObjectDelete(0, "SNIPER_PDH");
         ObjectCreate(0, "SNIPER_PDH", OBJ_HLINE, 0, 0, pdh);
         ObjectSetInteger(0, "SNIPER_PDH", OBJPROP_COLOR, clrRed);
         ObjectSetInteger(0, "SNIPER_PDH", OBJPROP_STYLE, STYLE_SOLID);
         ObjectSetInteger(0, "SNIPER_PDH", OBJPROP_WIDTH, 2);
        }
      if(pdl > 0.0)
        {
         ObjectDelete(0, "SNIPER_PDL");
         ObjectCreate(0, "SNIPER_PDL", OBJ_HLINE, 0, 0, pdl);
         ObjectSetInteger(0, "SNIPER_PDL", OBJPROP_COLOR, clrLime);
         ObjectSetInteger(0, "SNIPER_PDL", OBJPROP_STYLE, STYLE_SOLID);
         ObjectSetInteger(0, "SNIPER_PDL", OBJPROP_WIDTH, 2);
        }
      if(poc > 0.0)
        {
         ObjectDelete(0, "SNIPER_POC");
         ObjectCreate(0, "SNIPER_POC", OBJ_HLINE, 0, 0, poc);
         ObjectSetInteger(0, "SNIPER_POC", OBJPROP_COLOR, clrGold);
         ObjectSetInteger(0, "SNIPER_POC", OBJPROP_STYLE, STYLE_DASH);
         ObjectSetInteger(0, "SNIPER_POC", OBJPROP_WIDTH, 2);
        }
      ChartRedraw(0);
     }

   if(FileIsExist("chart_sync.png"))
      FileDelete("chart_sync.png");
   ChartScreenShot(0, "chart_sync.png", 1280, 720, ALIGN_RIGHT);
  }

void RenderHUD()
  {
   string roleStr = (InpNodeRole == ROLE_SENDER_MASTER) ? "SENDER_MASTER (:8022)" : "RECEIVER_SLAVE (:8013)";
   string hud = StringFormat(
      "🎯 MT5 UNIFIED SNIPER v10.5 [%s]\n"
      "• Engine Status: %s | M15 ATR: $%.2f\n"
      "• Intraday POC: $%.2f | Session VWAP: $%.2f\n"
      "• Active Positions: %d | Trailing Overrides: %d\n"
      "• Ratchet: 50%%->+25%% | 75%%->+50%% | 90%%->+75%% Floor + %.1fx ATR",
      roleStr, g_pyStatus, GetM15Atr(), g_pyPoc, g_pyVwap,
      PositionsTotal(), ArraySize(activeOverrides), InpFreeRunnerAtrMult
   );
   Comment(hud);
  }