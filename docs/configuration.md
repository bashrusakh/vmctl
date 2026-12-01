# vmctl configuration reference

`vmctl` reads two files from its application directory: the configuration
(`config/vmctl.yaml`) and the secrets (`secrets/esxi.env`). The installer
environment (`install.env`) is the third input: it is the source the
configuration is rendered from, and the tool compares the two.

The CLI uses the fixed runtime directory `/opt/vmctl`, defined in `bin/vmctl`.
The installer requires `APP_DIR=/opt/vmctl`; another value is rejected.

## `config/vmctl.yaml`

### `esxi`

| Key | Meaning |
| --- | --- |
| `host` | The host name or address of the ESXi host. |
| `user` | The account the helper calls use — the helper account, not the API account. |
| `ssh_port` | The SSH port of the ESXi host. |
| `ssh_key` | The **private** half of the vmctl → ESXi helper keypair. |
| `default_datastore` | The datastore a create targets when it names none. |
| `default_network` | The port group a create uses when it names none. |
| `vm_disk_format` | The format of the cloned disk: `thin`, `zeroedthick` or `eagerzeroedthick`. |
| `allow_minimal_vmx_fallback` | Whether a create may fall back to a minimal VMX when the template VMX cannot be read. It is `false` by default, and the installer does not set it. |

### `datastores`

A map of a datastore name to its description. The name is what
`--datastore` and the configuration of a template refer to.

| Key | Meaning |
| --- | --- |
| `path` | The path of the datastore on the ESXi host, `/vmfs/volumes/<name>`. |
| `deleted_dir` | The directory below `path` that holds the tombstones. It is `_deleted` by default. |
| `templates_dir` | The directory below `path` that holds the templates. It is `_templates` by default. |

### `templates`

A map of a template name to the template it describes. The name is what
`--template` refers to.

| Key | Meaning |
| --- | --- |
| `datastore` | The datastore the template itself is stored on — the source of the clone. |
| `path` | The directory of the template on that datastore. |
| `vmx` | The VMX file of the template. |
| `disk` | The VMDK file of the template. |
| `disk_gb` | The virtual capacity of the template disk, in GiB. It is the floor of `--disk-gb`: a request below it is refused before the VM is created. |
| `guest_os` | The guest OS of the VMX. |
| `cpu_hot_add` | Whether the VMX enables the hot-add of CPUs. |
| `memory_hot_add` | Whether the VMX enables the hot-add of memory. |
| `allowed_datastores` | The datastores the template may be placed on. Without it the template may only be placed on its own datastore. |
| `defaults` | The resources of the VMs created from the template: `cpu`, `ram_mb` and `disk_gb`. |

### `allowed_networks`

The port groups a create may use. A `--network` that is not in the list is
refused.

### `limits`

| Key | Meaning |
| --- | --- |
| `max_cpu` | The largest number of CPUs a VM may have. |
| `max_ram_mb` | The largest amount of memory a VM may have, in MiB. |
| `max_disk_gb` | The largest disk a VM may have, in GiB. |
| `max_vms_total` | The number of VM entities that may exist at the same time. The entities that hold a slot are the ones that are being created, that run and that are being deleted. |
| `max_vms_per_request` | The number of VMs a single request may create. |

### `defaults`

The access parameters of a create. The resources of a VM come from the
selected template, not from here.

| Key | Meaning |
| --- | --- |
| `user` | The guest user cloud-init creates in the new VM — the fallback of `--user`. |
| `ssh_key_file` | The **public** key of the guest-login keypair — the fallback of `--ssh-key-file`. |

### `protected_vms`

The names `vmctl delete` refuses to delete. The installer example includes `router`, `dns`, `backup`, `vcenter`, `openclaw` and `moltis`; adjust the list to match the infrastructure. `hermes` is not a required or special VM name.

### `security`

| Key | Meaning |
| --- | --- |
| `allow_direct_esxi` | Whether the break-glass direct backend may be enabled with `--allow-direct-esxi`. It is `false` by default. |

### `delete`

| Key | Meaning |
| --- | --- |
| `deleted_dir` | The directory that holds the tombstones, relative to the datastore. |

## `secrets/esxi.env`

The secrets of the ESXi connection. The file is read as a list of
`export NAME='value'` lines.

| Variable | Meaning |
| --- | --- |
| `ESXI_HOST` | The host name or address of the ESXi host. |
| `ESXI_USER` | The account the helper calls use — the helper account. |
| `ESXI_SSH_PORT` | The SSH port of the ESXi host. |
| `ESXI_SSH_KEY` | The **private** half of the vmctl → ESXi helper keypair. |
| `GOVC_URL` | The URL of the vSphere API of the ESXi host. |
| `GOVC_USERNAME` | The account `govc` authenticates with — the API account. |
| `GOVC_PASSWORD` | The password of that account. |
| `GOVC_INSECURE` | Whether `govc` skips the verification of the TLS certificate. |
| `GOVC_DATASTORE` | The default datastore of `govc`. |
| `GOVC_NETWORK` | The default port group of `govc`. |

The file has mode `0600` and belongs to the runtime user.

## `install.env`

The environment of the installer. It is the source the configuration is
rendered from, so the two have to be changed together: `vmctl create`
refuses to run when the configuration and the installer environment drift
apart, and `vmctl sync-check` reports the drift.

| Variable | Meaning |
| --- | --- |
| `ESXI_HOST` | The host name or address of the ESXi host. |
| `ESXI_ROOT_USER` | The root account of the ESXi host — the bootstrap account. |
| `ESXI_ROOT_PORT` | The SSH port of the ESXi host, for the bootstrap. |
| `ESXI_ROOT_SSH_KEY` | The private key the bootstrap uses. It is optional. |
| `DATASTORES` | The datastores of the installation, comma-separated. |
| `DEFAULT_DATASTORE` | The datastore a create targets by default. It has to be in `DATASTORES`. |
| `DEFAULT_NETWORK` | The port group a create uses by default. |
| `ALLOWED_NETWORKS` | The port groups a create may use, comma-separated. It has to contain `DEFAULT_NETWORK`. |
| `VMCTL_TEMPLATES_JSON` | The templates of the installation, as a JSON object. Each template names its `datastore`, `path`, `vmx` and `disk`, and may name `disk_gb`, `allowed_datastores` and `defaults`. |
| `GUEST_USER` | The guest user cloud-init creates in the new VMs — the fallback of `--user`. |
| `GUEST_SSH_KEY_FILE` | The **public** key of the guest-login keypair — the fallback of `--ssh-key-file`. Empty means the installer generates a keypair of its own. |
| `AGENT_USER` | An existing local Linux account allowed to run `vmctl` as the runtime user through the sudoers rule. |
| `VMCTL_USER` | The runtime user of `vmctl`. It owns the state, the locks, the logs and the secrets. |
| `VMCTL_GROUP` | The group of the runtime user. |
| `API_USER` | The account `govc` authenticates with on the ESXi host. |
| `SSH_USER` | The account the helper calls use on the ESXi host. The public half of the vmctl → ESXi helper keypair is authorised for it. |
| `API_PASS` | The password of the API account. Empty means the installer generates one. |
| `SSH_PASS` | The password of the helper account. Empty means the installer generates one. |
| `SSH_ROLE` | The role of the helper account: `Admin`, `ReadOnly` or `NoAccess`. |
| `INSTALL_HELPER` | Whether the forced-command helper is installed on the ESXi host. |
| `APP_DIR` | Must be `/opt/vmctl`. The CLI uses this fixed runtime path. |
| `VMCTL_HOST_IP` | Source address of the management host that reaches ESXi. It is written into the `from=` restriction of the helper account's `authorized_keys`. Empty means the installer detects it. |
| `MAX_CPU`, `MAX_RAM_MB`, `MAX_DISK_GB`, `MAX_VMS_TOTAL`, `MAX_VMS_PER_REQUEST` | The limits of the installation. |
| `VM_DISK_FORMAT` | The format of the cloned disk: `thin`, `zeroedthick` or `eagerzeroedthick`. |
| `PROTECTED_VMS` | Optional comma-separated names that `vmctl delete` refuses to delete. Empty means no VM names are protected by default. |
| `GOVC_INSECURE` | Whether `govc` skips the verification of the TLS certificate. |
| `DRY_RUN` | Whether the installer reports instead of changing anything. |

`install.env.example` is the annotated template of this file. The generated
passwords are written to `<APP_DIR>/secrets/generated-passwords.txt`.

## The defaults of a create

A create needs only `--name` and `--template` when the configuration carries
the defaults. The value of every parameter comes from the first place that
has one:

| Parameter | Falls back to |
| --- | --- |
| The CPU, the memory and the disk size | `templates.<template>.defaults` |
| The guest user | `defaults.user` |
| The guest-login key | `defaults.ssh_key_file` |
| The target datastore | `esxi.default_datastore` |
| The port group | `esxi.default_network` |
| The addressing | DHCP |

A default that is not configured is an error that names the missing key.
The defaults are resolved and validated before the state of the VM is written
and before the datastore is touched, so a create that cannot be satisfied
leaves nothing behind.
