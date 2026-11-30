import sys
from pathlib import Path

if __name__ == "__main__":
    # -I drops the working directory from imports. Only add our trusted application root.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.services.indicator_limits import restrict_worker

    restrict_worker()
    from app.services.indicator_process import worker_main

    print('{"ready":true}', flush=True)
    worker_main()
