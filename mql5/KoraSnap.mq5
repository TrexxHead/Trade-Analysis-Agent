//+------------------------------------------------------------------+
//| KoraSnap.mq5 - screenshots of your MT5 charts for Kora's alerts  |
//|                                                                  |
//| Attach to ANY one chart and leave it running. When Kora finds a   |
//| setup it drops a request file in MQL5\Files; this EA opens that   |
//| symbol/timeframe with your template, draws Kora's entry, stop and |
//| targets, saves a PNG and closes the chart again.                  |
//|                                                                  |
//| It NEVER places, modifies or closes trades - it has no trading    |
//| code at all, so "Algo Trading" can stay off.                      |
//+------------------------------------------------------------------+
#property copyright "Kora Terminal"
#property version   "1.00"
#property description "Takes chart screenshots for Kora's alerts. Never trades."

input string InpTemplate  = "";     // Template to apply (e.g. "Kora.tpl"); blank = your default.tpl
input int    InpWidth     = 1280;   // Screenshot width (px)
input int    InpHeight    = 720;    // Screenshot height (px)
input bool   InpDrawPlan  = true;   // Draw Kora's entry / stop / targets on the chart

const string REQ = "kora_snap_req.txt";

int OnInit()
  {
   EventSetMillisecondTimer(500);
   Print("KoraSnap ready - waiting for Kora's snapshot requests (this EA never trades).");
   return(INIT_SUCCEEDED);
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
  }

ENUM_TIMEFRAMES ToTf(const string s)
  {
   if(s=="M1")  return(PERIOD_M1);
   if(s=="M5")  return(PERIOD_M5);
   if(s=="M15") return(PERIOD_M15);
   if(s=="M30") return(PERIOD_M30);
   if(s=="H1")  return(PERIOD_H1);
   if(s=="H4")  return(PERIOD_H4);
   if(s=="D1")  return(PERIOD_D1);
   return(PERIOD_H1);
  }

void HLine(const long cid, const string name, const double price, const color clr, const int width, const string text)
  {
   if(price<=0.0) return;
   ObjectCreate(cid, name, OBJ_HLINE, 0, 0, price);
   ObjectSetInteger(cid, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(cid, name, OBJPROP_WIDTH, width);
   ObjectSetInteger(cid, name, OBJPROP_STYLE, STYLE_DASH);
   ObjectSetInteger(cid, name, OBJPROP_BACK, false);
   ObjectSetString(cid, name, OBJPROP_TEXT, text);
  }

void Box(const long cid, const string name, const datetime t1, const datetime t2, const double p1, const double p2, const color clr)
  {
   if(p1<=0.0 || p2<=0.0) return;
   ObjectCreate(cid, name, OBJ_RECTANGLE, 0, t1, p1, t2, p2);
   ObjectSetInteger(cid, name, OBJPROP_COLOR, clr);
   ObjectSetInteger(cid, name, OBJPROP_FILL, true);
   ObjectSetInteger(cid, name, OBJPROP_BACK, true);
  }

void OnTimer()
  {
   if(!FileIsExist(REQ)) return;
   int h = FileOpen(REQ, FILE_READ|FILE_TXT|FILE_ANSI);
   if(h==INVALID_HANDLE) return;
   string line = FileReadString(h);
   FileClose(h);
   FileDelete(REQ);

   // id|symbol|tf|entry|stop|tp1|tp2|direction|title
   string f[];
   int n = StringSplit(line, '|', f);
   if(n < 3) return;
   string id  = f[0];
   string sym = f[1];
   ENUM_TIMEFRAMES tf = ToTf(f[2]);
   double entry = (n > 3) ? StringToDouble(f[3]) : 0.0;
   double stop  = (n > 4) ? StringToDouble(f[4]) : 0.0;
   double tp1   = (n > 5) ? StringToDouble(f[5]) : 0.0;
   double tp2   = (n > 6) ? StringToDouble(f[6]) : 0.0;
   string title = (n > 8) ? f[8] : "";

   string status = "ok";
   SymbolSelect(sym, true);
   long cid = ChartOpen(sym, tf);
   if(cid == 0)
     {
      status = "error: could not open " + sym + " (" + IntegerToString(GetLastError()) + ")";
     }
   else
     {
      if(InpTemplate != "") ChartApplyTemplate(cid, InpTemplate);
      ChartSetInteger(cid, CHART_AUTOSCROLL, true);
      ChartSetInteger(cid, CHART_SHIFT, true);
      ChartSetDouble(cid, CHART_SHIFT_SIZE, 18.0);
      ChartSetInteger(cid, CHART_SHOW_OBJECT_DESCR, true);
      Sleep(1200);                       // let history load and the template's indicators draw
      if(InpDrawPlan && entry > 0.0)
        {
         datetime t1 = TimeCurrent();
         datetime t2 = t1 + PeriodSeconds(tf) * 14;
         Box(cid, "kora_risk",   t1, t2, entry, stop, C'90,30,30');
         Box(cid, "kora_reward", t1, t2, entry, tp2,  C'25,80,45');
         HLine(cid, "kora_entry", entry, clrDodgerBlue, 2, "Kora entry");
         HLine(cid, "kora_sl",    stop,  clrRed,        1, "Kora SL");
         HLine(cid, "kora_tp1",   tp1,   clrLimeGreen,  1, "Kora TP1");
         HLine(cid, "kora_tp2",   tp2,   clrLimeGreen,  1, "Kora TP2");
        }
      if(title != "")
        {
         ObjectCreate(cid, "kora_title", OBJ_LABEL, 0, 0, 0);
         ObjectSetInteger(cid, "kora_title", OBJPROP_CORNER, CORNER_LEFT_UPPER);
         ObjectSetInteger(cid, "kora_title", OBJPROP_XDISTANCE, 10);
         ObjectSetInteger(cid, "kora_title", OBJPROP_YDISTANCE, 22);
         ObjectSetInteger(cid, "kora_title", OBJPROP_FONTSIZE, 11);
         ObjectSetInteger(cid, "kora_title", OBJPROP_COLOR, clrGold);
         ObjectSetString(cid, "kora_title", OBJPROP_TEXT, title);
        }
      ChartRedraw(cid);
      Sleep(400);
      if(!ChartScreenShot(cid, "kora_snap_" + id + ".png", InpWidth, InpHeight, ALIGN_RIGHT))
         status = "error: screenshot failed (" + IntegerToString(GetLastError()) + ")";
      Sleep(300);
      ChartClose(cid);
     }

   int d = FileOpen("kora_snap_" + id + ".done", FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(d != INVALID_HANDLE)
     {
      FileWriteString(d, status);
      FileClose(d);
     }
  }
//+------------------------------------------------------------------+
