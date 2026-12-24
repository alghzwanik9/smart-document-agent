from pathlib import Path
import runpy

target = Path(__file__).resolve().parent.parent / "frontend" / "views" / "4_Accountant_Hub.py"
runpy.run_path(str(target), run_name="__main__")
