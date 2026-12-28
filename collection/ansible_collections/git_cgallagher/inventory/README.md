# git_cgallagher.inventory (old name)

The collection is now called **`appalachiancloud.ais`**. This one holds no code. It redirects the
old names, so playbooks and inventory files written for `git_cgallagher.inventory` keep working:

- the modules (`git_cgallagher.inventory.node` and the others),
- the inventory plugin (`plugin: git_cgallagher.inventory.db`),
- the `module_defaults` group (`group/git_cgallagher.inventory.inventory`).

Install `appalachiancloud.ais` as well, at the same version. It is not declared as a dependency,
because `ansible-galaxy` would look for it on Ansible Galaxy, where neither collection is published.

If `ansible.cfg` sets `enable_plugins`, change it together with the inventory file: with only
`appalachiancloud.ais.db` enabled, a file that still says `plugin: git_cgallagher.inventory.db`
is refused.

To stop needing this collection, replace `git_cgallagher.inventory` with `appalachiancloud.ais` in
your playbooks, inventory files and `ansible.cfg`, then remove it.
