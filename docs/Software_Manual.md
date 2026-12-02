# Manual Raspbian Installation

## Operating System Installation

The recommended installation for this project is on a Raspberry Pi machine using Raspbian. The Raspbian OS can be downloaded from the following location:

   * https://www.raspberrypi.org/downloads/raspbian/

You can flash the Raspbian OS using the tools listed on the following page:

   * https://www.raspberrypi.org/documentation/installation/installing-images/README.md

## Install Required Packages (Debian/Ubuntu/Raspbian)

The following packages are required to fetch and install the TWCManager project. These are the minimal required packages to start the installation process, during which any other required dependencies will be fetched automatically.

```
sudo apt-get update
sudo apt-get install -y ca-certificates git make python3 lsb-release
```

### Note for Raspberry Pi OS Bookworm / Debian Bookworm and later

Recent versions of Raspberry Pi OS and Debian (Bookworm / version 12 and later) enforce PEP 668 "externally managed environments", which prevents `pip3 install` from installing packages into the system Python environment without an explicit override.

Use the venv-based install on these systems. In particular, the legacy system-wide `make install` cannot upgrade Trixie's APT-managed pip, even with `--break-system-packages`. The fresh-install venv fix is on `main`; when following the checkout examples below on Trixie, use `main` rather than `v1.4.0`.

```
sudo make venv-install
```

This installs TWCManager into `/home/twcmanager/venv` and sets up the `twcmanager` service account and configuration without replacing an existing `config.json`. Then use the [venv systemd instructions](#using-the-venv-based-install-with-systemd) below.

## Default to Python3

TWCManager requires a minimum of Python 3.8, and pip refuses to install it on anything older. Gen3 Wall Connector support needs Python 3.9, because it needs pymodbus 3.8 or later.

Raspberry Pi OS 11 (Bullseye) ships with Python 3.9. Older releases (Buster ships 3.7, Stretch 3.5) cannot run TWCManager: upgrade the operating system, or use [pyenv](pyenv.md) to install a newer Python interpreter.

Older Python versions may show the following error when running ```setup.py```:

```
Traceback (most recent call last):
  File "setup.py", line 3, in <module>
    from setuptools import setup, find_namespace_packages
ImportError: cannot import name find_namespace_packages
```

This indicates an older version of setuptools is installed. To resolve this issue, run the following command:

```
pip3 install --upgrade setuptools
```

### Raspberry Pi OS / Raspbian Bullseye (11)

There is no need to change the python intepreter to python3 in Bullseye, this is the default.

### Raspberry Pi OS / Raspbian Buster

Buster's Python 3.7 is below TWCManager's minimum; see above. For older TWCManager versions, you may need to set python3 as your default python interpreter version on Raspberry Pi OS / Debian Buster. The following command will set python 3.7 as your default interpreter.

```
sudo update-alternatives --install /usr/bin/python python /usr/bin/python2.7 1
sudo update-alternatives --install /usr/bin/python python /usr/bin/python3.7 2
```

You can check that this command has been successful by running ```python --version``` and checking that the version is python3.

### Raspbian Stretch

Please note that Raspbian Stretch will no longer be supported as of v1.2.4 of TWCManager. The following instructions are relevant for versions earlier than this.

You may need to set python3 as your default python interpreter version on Debian/Ubuntu. The following command will set python 3.5 as your default interpreter.

```
sudo update-alternatives --install /usr/bin/python python /usr/bin/python2.7 1
sudo update-alternatives --install /usr/bin/python python /usr/bin/python3.5 2
```

You can check that this command has been successful by running ```python --version``` and checking that the version is python3.

## Clone GIT Repository and copy files

During this step, the source code and all related files will be cloned from the GitHub repository and installed into the appropriate location on your system.

We have two versions of the codebase that you may want to check out. The stable version is **v1.4.0**, which will only change for stability or urgent fixes. To check out **v1.4.0**, follow these steps:


```
git clone https://github.com/ngardiner/TWCManager
cd TWCManager
git checkout v1.4.0
sudo apt-get install -y python3-pip python3-setuptools python3-dev
sudo make install
```

Alternatively, the **main** branch is the development branch, where all of the new ideas and features are tested prior to becoming the stable branch. This version has more features, but we can't guarantee stability.

```
git clone https://github.com/ngardiner/TWCManager
cd TWCManager
git checkout main
sudo make venv-install
```

## Optional: Bluetooth (TeslaBLE)

To control cars over Bluetooth, build ```tesla-control``` with ```make tesla-control``` and install the ```bluez``` package (```sudo apt-get install -y bluez```) for range scans. See [TeslaBLE](modules/Vehicle_TeslaBLE.md).

## Configure TWCManager
After performing the installation tasks above, edit the /etc/twcmanager/config.json file and customize to suit your environment. See [Supported setups](README.md#supported-setups) for the charging stations, car connections and energy sources you can combine. A Gen3-only or car-only install needs no Gen2 RS-485 adapter and no change to the ```interface``` settings (1.4.1); a Gen3 still needs its own RS-485 adapter, wired to its Neurio meter terminals.

The following documents provide detail on specific areas of configuration:

   * [Policy Customization](PolicyCustomization.md)

## Running TWCManager
For a venv install, start TWCManager with the venv interpreter:

```
sudo -u twcmanager /home/twcmanager/venv/bin/python3 -m TWCManager
```

For a system-wide install, use:

```
sudo -u twcmanager python3 -m TWCManager
```

### Monitoring the script operation

After starting TWCManager, the script will run in the foreground and will regularly update with the current status. An example output is as follows:

<pre>
11:57:49: <b>SHA 1234</b>: 00 <b>00.00/00.00A</b> 0000 0000  <b>M</b>: 09 <b>00.
00/17.00A</b> 0000 0000
11:57:49: Green energy generates <b>4956W</b>, Consumption <b>726W</b>, Charger Load <b>0W</b>
          Limiting car charging to 20.65A - 3.03A = <b>17.62A</b>.
          Charge when above <b>6A</b> (minAmpsPerTWC).
</pre>

   * SHA 1234 is the reported TWC code for each of the Slave TWCs that the Master is connected to.
   * The 00.00/00.00A next to the Slave TWC code is the current number of amps being utilised and the total number of amps available to that slave. The master divides the total amperage available for use between the connected slaves.
   * M is the same values for the Master device (our script). It shows current utilization and total available amps (in this case, 17A) available for all connected slaves.

   * The second line shows the green energy values detected. In this case, the attached green energy device (solar inverter) is reporting 4956W being generated from solar, 726W being used by other household appliances, and no load being generated by the charger. As we charge a vehicle, that value will increase and maybe subtracted from the consumption value if configured to do so.
   * The line below this reports the same values but in amps instead of watts.
   * The final line shows the minAmpsPerTWC value, which is the minimum number of amps that the master must offer each slave before we tell the attached vehicle to charge (via the Tesla API).

## Running TWCManager as a Service

The following commands make TWCManager run automatically (as a service) when the Raspberry Pi boots up.

If you installed into a venv, use the instructions below instead. For a system-wide install, enable the service with the following commands. The `--now` flag starts it immediately.

```
sudo cp contrib/twcmanager.service /etc/systemd/system/twcmanager.service
sudo systemctl enable twcmanager.service --now
```

   * Note: The ```systemd``` service file runs the installed TWCManager package as the ```twcmanager``` user with ```/usr/bin/python3```, so it does not depend on where you cloned the source.

### Using the venv-based install with systemd

If you installed via `sudo make venv-install`, update the `ExecStart` line in the service file to use the venv interpreter before enabling it:

```
sudo cp contrib/twcmanager.service /etc/systemd/system/twcmanager.service
sudo sed -i 's|ExecStart=.*|ExecStart=/home/twcmanager/venv/bin/python3 -u -m TWCManager.TWCManager|' /etc/systemd/system/twcmanager.service
sudo systemctl daemon-reload
sudo systemctl enable twcmanager.service --now
```

If you used a custom venv path (`make venv-install VENV_DIR=/path/to/venv`), substitute that path accordingly.

To check the output of the TWCManager service as it runs in the background, use the following command:
```
journalctl -f
```
To disable the TWCManager service permanently use the following command.  This will persist after rebooting.
```
sudo systemctl disable twcmanager
```

## Upgrading TWCManager

### Stable Release

From version v1.2.4 of TWCManager and beyond, you can use pip to upgrade TWCManager to the latest stable version.

To upgrade TWCManager to the latest version:

```
sudo pip3 install --upgrade twcmanager
```

On Raspberry Pi OS Bookworm / Debian Bookworm and later, use:

```
sudo pip3 install --break-system-packages --upgrade twcmanager
```

Or if you installed via `sudo make venv-install`:

```
/home/twcmanager/venv/bin/pip install --upgrade twcmanager
```

### Development Version

If you would prefer to upgrade to the latest Development release, you should do the following:

   * Enter the directory in which the TWCManager sources are downloaded

```
cd /home/pi/TWCManager
```

   * Download the latest updates using git

```
git pull
```

    * Update the TWCManager package using the same install method as before. For a venv install:

```
sudo make venv-install
```
