import sys,unittest
from pathlib import Path
root=Path(__file__).parent
sys.path.insert(0,str(root/'tests'))
suite=unittest.defaultTestLoader.discover(str(root/'tests'),pattern='test_*.py')
result=unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(not result.wasSuccessful())
