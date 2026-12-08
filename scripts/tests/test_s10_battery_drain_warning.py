import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]


class BatteryDrainWarningTests(unittest.TestCase):
    def test_real_java_threshold_and_no_clock_or_network_writes(self):
        source=ROOT/'packages/ArtisanControl/src/com/artisanrom/control/RootBrokerBatteryDrain.java'
        text=source.read_text()
        self.assertNotIn('scaling_',text)
        self.assertNotIn('percent_margin',text)
        self.assertNotIn('java.net',text)
        self.assertNotIn('Files.write',text)
        with tempfile.TemporaryDirectory(prefix='s10-drain-test-') as td:
            work=Path(td)
            stub=work/'android/os/SystemClock.java';stub.parent.mkdir(parents=True)
            stub.write_text('package android.os; public final class SystemClock { public static long elapsedRealtime(){return 0;} }')
            probe=work/'DrainTest.java'
            probe.write_text('''package com.artisanrom.control;
public class DrainTest {
 static void check(boolean b){if(!b)throw new AssertionError();}
 public static void main(String[] args){
  check(!RootBrokerBatteryDrain.rapidDrain(60000,20));
  check(!RootBrokerBatteryDrain.rapidDrain(1800000,9));
  check(RootBrokerBatteryDrain.rapidDrain(1800000,10));
  check(!RootBrokerBatteryDrain.rapidDrain(3600000,10));
  check(RootBrokerBatteryDrain.rapidDrain(3600000,20));
  check(!RootBrokerBatteryDrain.rapidDrain(7200000,40));
  check(!RootBrokerBatteryDrain.rapidDrain(1800000,80));
  check(!RootBrokerBatteryDrain.rapidDrain(1800000,-2));
 }
}''')
            subprocess.run(['javac','--release','8','-d',str(work),str(source),str(stub),str(probe)],check=True,capture_output=True)
            subprocess.run(['java','-cp',str(work),'com.artisanrom.control.DrainTest'],check=True,capture_output=True)


if __name__=='__main__': unittest.main()
