"""打包入口：PyInstaller 以它作为分析起点，保证 app 作为包被完整收集。"""

import sys

from app.main import main

if __name__ == "__main__":
    sys.exit(main())
