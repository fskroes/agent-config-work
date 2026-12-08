import os
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import guard

sys.exit(guard.main())
