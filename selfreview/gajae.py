"""Serve the real built Gajae UI with its isolated backend, without Vite HMR."""
import os
from pathlib import Path

def main():
    home=Path(os.environ["HOME"]).resolve()
    root=Path.cwd()
    if not (root/"dist"/"index.html").is_file():
        raise RuntimeError("Build the Gajae frontend before launching QA")
    # The runner has already created a disposable HOME for this exact checkout.
    # Reuse the upstream isolated-environment helper, retaining seeded mock models.
    code = """
import { isolatedQaEnvironment } from './scripts/start-isolated-dev.mjs';
import { spawn } from 'node:child_process';
const env = isolatedQaEnvironment({
  parentEnv: process.env, qaHome: process.env.HOME,
  host: '127.0.0.1', vitePort: '5174', serverPort: '3101'
});
const child = spawn('npm', ['run', 'server:dev'], {env, stdio:'inherit'});
child.once('error', error => {console.error(error); process.exitCode=1;});
child.once('exit', (code, signal) => {process.exitCode=signal ? 1 : (code ?? 1);});
"""
    os.execvpe("node",["node","--input-type=module","-e",code],os.environ)

if __name__=="__main__":
    main()
