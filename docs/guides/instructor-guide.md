# Agoge Instructor Guide

Agoge lets instructors publish reusable lab templates, create course lab deployments, and monitor each learner's environment.

> **Agoge terminology**
>
> - A **lab template** is the reusable definition in the Lab Catalog.
> - A **Lab** is an instructor-created course assignment with an expiration date and roster or join code.
> - A **Workout** is one learner's environment within that Lab. Some current buttons and status messages use the word Workout.

## Before you begin

You need an Agoge account with instructor permission. Your deployment administrator must also have configured any LMS connection, reusable server images, and sufficient Google Cloud quota for the number of concurrent learner environments you plan to run.

Choose expiration dates and capacities conservatively. Allow time for late work, but avoid leaving unused resources available longer than necessary.

## Quick navigation

| Task | Current interface path |
| --- | --- |
| View active or expired Labs | **Teachers → Existing Labs** |
| Build a Lab from a template | **Teachers → Lab Catalog** |
| Start or monitor a digital twin | **Teachers → Connected Labs** |
| Inspect a physical lab connection | **Teachers → Existing Labs → select the Lab → WireGuard route** |
| Create a specification | **Teachers → Lab Catalog → Create specification → Lab type → Continue** |
| View, edit, or download a specification | **Teachers → Lab Catalog → select the specification name** |
| Validate or replace a JSON file | **Teachers → Lab Catalog → specification row menu** |
| Manage Compute Engine images | **Teachers → Manage Servers → Server images** |
| Manage Raspberry Pi images and lab configuration files | **Teachers → Manage Servers → Lab files** |
| Configure your LMS connection | Account menu → **Settings** |

## Build a Lab from the catalog

1. Open **Teachers → Lab Catalog**.
2. Select a template name to review its description and details.
3. Click **Build** on that template’s row.
4. Set **Expires** to the final date and time learners should have access. Include any planned late-work window.
5. For a join-code Lab, set **Max number of students** from 1 to 100. This is the maximum number of learner Workouts that can be claimed, not merely an expected enrollment.
6. If the Lab is connected to an LMS, enable **Build with LMS**, select the configured provider, and choose the **Course Code**.
7. Confirm with the dialog's **Build Lab** button.
8. Wait for Agoge to open the Lab detail page. The page contains the Lab summary, expiration controls, distribution information, and **Student Lab Workouts** table.

A join-code build creates the Lab record first. Agoge provisions an individual Workout when each learner claims the Lab. An LMS build uses the course roster; select the required learner rows in **Student Lab Workouts** and click **Build** when their Workouts need to be provisioned.

### LMS notes

Only use an LMS provider that your deployment administrator has configured and tested. The current backend supports Canvas and Google Classroom workflows. Blackboard may appear in some interface lists but is not supported by the current unit-build backend unless your deployment includes a compatible extension.

For Canvas, configure the **API Key (Canvas)** and **URL (Canvas)** under **Settings** before building the Lab. LMS-specific setup varies by institution, so do not include credentials in lab instructions or repository files.

## Start a digital twin

Select **Build** on a **Digital Twin Only** specification in the Lab Catalog
to open the session form with its name filled in. To start a session directly,
open **Teachers → Connected Labs** and choose **Start digital twin**. Select
the **Physical lab**, set the duration, and choose **Start session**. The lab's
five-digit MQTT topic ID is the **Lab Connection ID** students enter. The
equipment or simulator publishes using the settings installed by the lab operator.

If your lab is missing, ask the hub administrator to confirm its MQTT topic ID
and access for your site. See [Register or edit a physical lab](../operations/shared-server-manager.md#register-or-edit-a-physical-lab).

For a cloud-connected lab with a digital twin, build the cloud lab first.
Open **Manage digital twin** on its instructor details page and choose
**Enable digital twin**. Confirm the **Physical lab** and set the duration.
Agoge preselects the cloud lab's registered physical lab when it is available
for Digital Twin. Share the **Lab Connection ID** shown for the digital twin.
The cloud gateway has its own connection number. You can also use these steps
to add a digital twin to an existing WireGuard cloud lab.

### Have students join on a VR headset

1. Share the headset join link shown for the session and its five-digit **Lab Connection ID** with your class.
2. On each headset, open the link in the browser, enter the code and join. Students can use the same code on several headsets without signing in. For UALR, the join page is `https://app.agoge-labs.com/ualr/digital-twins/join/`.
3. Open **Monitor connections** in **Connected Labs** to check headset connections and telemetry. Anyone with the site link and active code can view the session. End the session when the class finishes. The same physical lab uses the same code the next time you start a session.

See the [Connected Lab architecture](../operations/connected-lab-architecture.md)
for the connectivity and resource requirements of each lab configuration.

## Build a WireGuard remote Lab

### Ask an administrator to prepare the physical lab

Ask your hub administrator to open **Physical labs** in the Agoge Hub and register
or enable the lab for your child site. Give them the site name, physical lab name
or ID, and the equipment you need to use. The lab operator supplies the router's
WireGuard public key and the equipment subnet, then configures the router with the
assigned hub endpoint. If your site is missing from the access list, ask your
deployment administrator to connect it to the hub first.
[Agoge Hub](https://hub.agoge-labs.com/) · [Physical lab setup for administrators](../operations/shared-server-manager.md#manage-physical-labs-from-the-hub)

A site administrator can maintain an existing **Direct** connection under
**Admins → Build Manager → Remote Labs**. Ask them to authorize your sign-in email
and confirm the remote peer is enabled. Both connection types require an
available physical lab and a checked-in student workstation image with a
working password-based SSH, RDP, or VNC display connection.

In **Physical lab (Remote peer)**, choose the physical lab your students need.
Each option shows **Shared hub** or **Direct**. A shared hub connection uses
the physical lab's registered LAN. The first student to start a Workout
connects the community gateway to the hub. When the last student stops,
Agoge releases that connection and keeps the hub running if other labs still
need it. Students use their normal workstations without configuring WireGuard.

### Use the uploaded WireGuard template

Ask your deployment operator to upload the reusable template if it is missing
from the catalog. [Template upload instructions](../operations/wireguard-provisioning.md#upload-a-starter-template-with-setuppy)

1. Sign in to the correct site and open **Teachers → Lab Catalog**. Refresh after
   the operator uploads the template.
2. Click **Build** on the uploaded WireGuard template’s row. Existing templates
   named **WireGuard Factory Lab** remain valid.
3. Select your available **Physical lab (Remote peer)**. The template already specifies the
   student workstation image; the registration supplies the private LAN CIDR.
4. Set **Expires** and **Max number of students**. For your first test, choose one
   student and a short future expiration. Leave **Build with LMS** disabled.
5. Click the dialog's **Build Lab** button and wait for the lab detail page.
6. Verify the assigned physical lab, connection ID, private LAN CIDR, endpoint
   and UDP port. Hub connections show the shared endpoint at `wg.agoge-labs.com`.
   Each community Lab has one shared Guacamole proxy for all students, with
   separate access to their own workstations. The
   WireGuard gateway and Guacamole proxy stop when idle. The first student
   session starts both automatically; the last student stop shuts both down. Optional service/tunnel telemetry does not determine lab
   build completion.
7. [Check the route and test equipment access](#check-the-wireguard-route)
   before sharing the lab with learners.

### Build directly without a catalog upload

1. Open **Teachers → Lab Catalog**, choose **Build lab** above the catalog, and select
   the built-in **WireGuard Remote Lab**.
2. Select an available **Physical lab (Remote peer)** and a checked-in **Student workstation
   image**. Confirm the Kali image selection if it is supplied by default.
3. Set the student capacity and expiration, then click **Build Lab**.
4. [Check the route and test equipment access](#check-the-wireguard-route)
   before sharing the lab with learners.

Agoge provisions the gateway and equipment routes for either build path. The
**Connection ID** identifies the Lab across gateway restarts. Lab details show
the current endpoint and port separately.

### Check the WireGuard route

Open the Lab from **Teachers → Existing Labs** and find **WireGuard route**
on its details page. Start or claim one test Workout so the shared gateway can
run. Agoge refreshes the route status every 15 seconds. Follow the route from
the student network through the cloud gateway and, for a shared connection,
the hub, then to the physical router and the equipment LAN.

- **Connected** indicates a WireGuard handshake within three minutes. For a
  shared connection, check **From cloud gateway** on the **Shared hub** row and
  the handshake on the **Physical router** row separately.
- If the gateway is starting or stopped, check the Workout state first. If only
  the physical side is waiting, ask the physical lab operator to check router
  power, internet access and the assigned UDP port. For a stale or unavailable
  report, give the administrator the **Connection ID** and the status shown for
  each affected hop.
- The equipment subnet describes the configured route. To verify a specific
  device, open the test Workout's browser workstation and try its known
  application endpoint. Stop the test Workout when finished.

[WireGuard troubleshooting for operators](../operations/wireguard-provisioning.md#troubleshoot-a-connection)

### Change the remote lab for an existing Lab

1. Stop every student Workout and wait for the shared gateway and Guacamole
   proxy to stop. If an
   instructor started the whole Lab manually, stop the Lab as well.
2. Wait for any shared hub connection to be released. On the Lab details card,
   open **Edit remote lab settings**.
3. Select an authorized, available physical lab. Review **Remote LAN for this
   lab (IPv4 CIDR)**. You can change this value for a direct connection.
4. Choose **Save remote lab settings**. The new assignment and network are saved
   for this Lab; the administrator's registered defaults are unchanged.
5. Start a student Workout. Agoge applies the saved gateway configuration and
   routes before starting the gateway. The Lab's connection ID stays the same.

The editor explains why settings cannot be changed while students or the gateway
are active. Other instructors' Labs and remote peers already assigned elsewhere
cannot be selected. Test access to the intended remote devices before resuming
class use; changing a CIDR does not reconfigure devices on that physical LAN.

Ask a hub administrator to change a shared physical lab registration. A site
administrator maintains direct registrations. For an existing connection that
needs to move to the hub, share the current Lab ID and registration with those
administrators. [Migration steps](../operations/wireguard-provisioning.md#move-an-existing-direct-connection-to-the-hub)

## Distribute a join-code Lab

The Lab detail card displays the learner claim URL, **Join Code**, **Copy Join Code**, and current **Capacity**.

Share all three of the following with learners:

1. The claim URL shown by Agoge.
2. The join code.
3. The [Agoge Learner Guide](learner-guide.md).

Ask learners to enter a valid email address consistently. Agoge uses that address to find the same Workout on a later visit, and the address is visible to the instructor. If your course requires a particular address, such as the LMS or institutional email, state that explicitly.

As learners claim the Lab, they appear in **Student Lab Workouts**. A learner who submits the same join code and normalized email again is returned to the existing Workout rather than consuming another seat.

## Monitor and manage a Lab

Open **Teachers → Existing Labs**. Choose the **Active Labs** or **Expired Labs** tab and select a Lab by its ID.

The Lab detail page provides these controls:

| Control | Purpose |
| --- | --- |
| **Extend By (days)** and **Extend Expiration** | Extend an active Lab before it expires |
| **View Workout** | Open the learner-facing environment for inspection |
| **Build** | Provision selected LMS roster Workouts |
| **Start** | Start the selected learner Workouts |
| **Stop** | Stop the selected Workouts while retaining normal disk state |
| **Rebuild Workout** | Recreate one learner environment; use only after confirming that replaceable learner work will not be lost |
| **Snapshot** | Snapshot all servers in the selected Workouts |
| **Manage Workout Snapshots** | Open the per-server Snapshot Manager for one Workout |
| **Assessment** | Review the selected learner's assessment responses |

Most table actions require selecting one or more learner rows first. Stopping unused Workouts reduces metered compute use; it does not change the Lab's expiration date.

Expired Labs remain listed under **Expired Labs**, and their recorded assessment data may still be reviewed. Build, start, stop, rebuild, snapshot, and extension actions are disabled after expiration, so extend access before the displayed deadline.

## View or change a catalog specification

In **Teachers → Lab Catalog**, select a specification name to review its
configuration. Choose **Edit** in the same dialog to change the existing
catalog entry if you have editing permission. The row menu also offers
**Edit in browser**. To keep the original and make a separate version,
choose **Create a copy** in that menu.

Choose **Download specification** from the details dialog to work with the
JSON locally. To update the existing entry from a file, choose **Replace from
file** in that row's menu. That dialog opens for the selected entry and lets you
download its current JSON before choosing a replacement.
In edit mode, **Download specification** exports your current draft, including
unsaved changes. You can download an incomplete draft to finish it locally.

## Validate and upload a lab specification

To add an entry from a JSON file, select **Create specification** and choose
**Upload from file** in the chooser dialog. Choose **Download JSON template**
in the upload dialog for a starting file. Use **Manage Servers** on the
destination site to find available image names.

1. Choose or drop the JSON file, then select **Validate**. Agoge checks the
   specification and looks up its boot images, assessment scripts, and
   supported site-hosted instruction references.
2. If validation confirms a dependency is missing, replace the reference or
   choose **Preview removing missing references**. Review the proposed
   removals. If a removed server or script leaves a dependent setting behind,
   download the cleaned JSON, correct the remaining issues, and validate the
   updated file.
3. When validation passes, choose **Save specification** to create an entry or
   **Save replacement** to update the selected entry. If that entry changes
   during your review, reopen it and validate against the current version
   before saving.

Use **Validate specification** in a row's menu to check its current saved
configuration. Validation reads the specification and dependencies without
building a lab. A cleanup preview changes only the proposed JSON. Agoge
reports a resource it cannot verify as an error, so resolve any access or
configuration issue before saving. After saving a cloud lab template, use
**Build** for a short test deployment to check provisioning and runtime behavior.

## Create a new lab template

1. Open **Teachers → Lab Catalog** and choose **Create specification** above the
   catalog.
2. In the chooser dialog, open the **Lab type** dropdown, select an option,
   and choose **Continue**. The editor opens over the catalog with the
   settings for that lab type. You can also choose **Upload from file**
   in the chooser to import JSON.

| Lab type | What the specification defines |
| --- | --- |
| **Solo lab** | An isolated cloud Workout for each learner |
| **Community lab** | Learner Workouts on a shared network, optionally with shared servers |
| **Cloud-connected lab** | Cloud Workouts and a WireGuard connection to a registered remote lab |
| **Digital Twin Only** | A VR telemetry session using the shared broker, without lab VMs |
| **Cloud-connected lab with digital twin** | A cloud-connected lab with a VR telemetry session for the selected physical lab |

In the editor, **Workspace type** under **Lab Summary** controls how
learner workspaces run. Its choices depend on the **Lab type** you chose
at creation and include Solo, Community, and CTF where applicable.

For cloud-connected specifications, choose the student workstation image in the
editor and select the remote lab when you build. A **Digital Twin Only**
specification contains summary and instruction fields. The editor describes
the connection and telemetry settings for the selected lab type. You choose the
physical lab and digital twin session duration when you [start the session](#start-a-digital-twin).
Use **Editor drafts** to resume an earlier edit. See the
[Connected Lab architecture](../operations/connected-lab-architecture.md)
for the resources each configuration uses.

For **Solo lab** and **Community lab**, the editor shows the configuration on
one page. Add networks before configuring server interfaces. Agoge saves the
complete specification when you select **Save specification**.

| Section | What to configure |
| --- | --- |
| **Lab Summary** | Name, Author, teacher and student instructions, Description, and optional Teaching Concepts |
| **Networks** | Network name, private IPv4 range in CIDR notation, and Promiscuous Mode when traffic monitoring is required |
| **Servers** | Reusable Server Image, machine type, disk size, network interface, addressing, visibility, sharing, and outbound-traffic settings |
| **Web Applications** | Optional application Name, Host Name, and Starting Directory |
| **Assessment** | Optional questions and automated assessment script configuration |

### Configure networks

The editor begins with an **external** network. Enter a valid private IPv4 range in CIDR notation. Enable **Promiscuous Mode** only when a server must observe network traffic for an exercise.

Add at least one network to the specification before configuring server interfaces.

### Configure servers

Add each server and select its reusable **Server Image**. Configure its machine type, disk size, and network interface. Available interface and server settings include:

- **Hide Server** to omit a server from the learner's server list.
- **Community Server** to share the server in a Community Lab.
- **Deny Outbound** to block traffic initiated from the server while retaining permitted local-network traffic.
- **Enable External NAT** when the exercise requires outbound internet access.
- **Enable Direct Connections** when learners should connect directly to the server.

Set connection credentials and protocols in the reusable server image's **Human Interaction** configuration under **Manage Servers**. The standard connection dialog presents RDP and SSH details. Verify any deployment-specific protocol extension before assigning it to learners.

### Configure web applications and assessments

Use **Add Web Application** to define an application by Name, Host Name, and optional Starting Directory. Agoge presents these as buttons on the learner page.

Assessments are optional. Add clear questions and, when needed, an assessment script and its install server. Verify exact-answer questions carefully because learners submit responses one question at a time.

### Draft and test an HTTP response check

Use **Assessment → HTTP response checks** to check an HTTP service on a
Linux server in a Solo lab. **Generate draft** uses the site's optional
[AI Integration](../operations/shared-project-setup.md#configure-ai-integration).

1. Save the Solo specification with a Linux workstation image that includes
   Python 3 and systemd. In **Lab catalog**, choose **Build** on its row and
   select **Build as assessment test**. Agoge creates a two-hour Lab with one
   Workout for your instructor account. On the lab's instructor page, select
   that Workout, choose **Build**, and wait for it to reach **Running**.
2. Reopen the same specification's editor. Under **HTTP response checks**,
   choose the **Target server**. To generate a draft, enter a
   **Learning objective** such as “Verify the local web service returns HTTP 200
   on /health.” Review the consent text, select the checkbox, and choose
   **Generate draft**.
   Agoge sends the objective, server name, image name, and operating system to
   the configured OpenAI model.
3. Review or enter the **Check title**, **Student instructions**, **HTTP port**,
   **HTTP path**, and **Expected HTTP status**. Set the expected status to the
   response that counts as success. The check sends a read-only HTTP GET from
   the selected VM to its own local service, such as port `8080` and path
   `/health`. Use ports `80`, `3000`, `5000`, `8000`, or `8080` and a
   plain path beginning with `/`. Choose an expected status between 200 and
   599. The check returns the HTTP status of the first response, including
   redirects, and uses fixed HTTP requests only.
4. Select **Test check**, choose a matching **Approved test workout** that is
   running, and select **Run test**. Review the result and the observed status
   when available. **Passed** means the service returned the expected status.
   **Failed** means the server returned a different status or the local service
   did not respond. **Unavailable** means Agoge could not run the check or get
   a result from the runner on the selected Workout.
5. Adjust the draft and test again as needed. Choose **Add reviewed check** and
   **Save specification** to keep the reviewed definition.

Build a fresh assessment test Workout after deployment because the test
runner is installed when Agoge provisions that Workout. The test uses an
instructor-owned environment and records no student grades. Existing questions
and assessment scripts continue to use the normal assessment workflow.

### Validate and save

Select **Save specification** to check the entire form and its referenced
resources. Agoge checks network and server references, selected machine types,
images, assessment scripts, and supported site-hosted instructions. Correct any
reported fields and save again. **Cancel → Discard changes** closes the draft
and leaves the existing catalog entry as it was.

After publishing a cloud lab template, build a short-lived, one-participant,
non-LMS Lab. Claim it with a test email and verify:

- Provisioning completes.
- Instructions open.
- Expected servers and web applications appear.
- Direct and Guacamole connections work.
- Network restrictions behave as intended.
- Assessment answers evaluate correctly.
- Stop, start, snapshot, and restore work as expected.

## Create and edit Markdown instructions

Agoge supports separate instructor and learner instruction documents.

1. In **Lab Summary**, locate **Teacher Instructions** or **Student Instructions**.
2. Select an existing document, or use **Create New Teacher File** or **Create New Student File**.
3. Enter a **File Name** and click **Create**. The Markdown editor opens in a new tab.
4. Write the instructions and click **Save**.
5. Return to the template editor and confirm that the intended document is selected.
6. Use the pencil action to reopen an existing instruction document for editing.

Teacher instructions appear on the instructor's Lab detail page. Student instructions appear behind the learner's **Instructions** button.

Effective learner instructions normally include prerequisites, objectives, expected time, connection target, ordered tasks, required evidence, assessment expectations, and cleanup. Never include permanent credentials or sensitive institutional data.

## Manage reusable server images

Reusable server images provide the operating system, applications, data, and connection configuration used by lab templates.

### Images shared across sites

The **Scope** column shows **Shared across sites** or **This site only**. To update the software or files in a shared image, choose **Copy and check out** and name the copy. Agoge copies the saved image into the site before creating the working server. Use the new image name in labs that should pick up your changes. Other sites continue to use the shared image.

For an image marked **This site only**, choose **More → Copy and check out** to make a separate version. Agoge copies the last checked-in image and starts a working server under the new name.

To change only the description, machine type, or connection settings, open **More → Copy and edit settings** on the shared image.

### Modify an existing image

1. Open **Teachers → Manage Servers**.
2. Choose **Check out** to create a working server from the saved image. If a checked-out server is stopped, choose **Start server**.
3. Wait for **Ready to connect**, then choose **Connect**. Make and verify your changes on the working server.
4. Choose **Check in** when you're ready to save the reusable image. The status bar follows the server stop, snapshot, image creation, verification, and working-server cleanup. These steps can take several minutes.
5. When the row returns to **Checked in**, build a pilot lab using the updated image.

If Agoge times out waiting for the disk snapshot, the working server stays checked out and the previous image remains available for labs. The status text identifies the stage that failed.

If the replacement image takes longer to create, choose **Recheck check-in** when it appears on the server row. Agoge checks the image in Compute Engine against the snapshot from that check-in. Once the image is ready and verified, Agoge finishes check-in and cleans up the working server. You can use the same action for an earlier image-creation failure.

The **More** menu includes **Edit settings**, **Manage snapshots**, and **Stop server** where available. Choose **Discard changes** to delete the working server and keep the previous saved image, if one exists.

### Create a new image

Choose **Create image**, select an existing project or global base image, and provide the server name, disk size, description, labels, authorization settings, and display support as required. Use the status and actions on the new row to connect, verify your changes, and check in the image.

Checked-out or running template servers incur cloud cost. Stop them when not in use and check them in promptly after validation.

### If base images are missing from the creation page

The **Machine Configuration → Server Image** selector combines public OS images with custom Agoge images. Each catalog can be used independently, so a new project can create its first custom server from a public Ubuntu, Debian, or Windows image.

1. Expand **Server Image** and choose **Clear Filter** to remove any project filter.
2. If public images are still missing, ask a project administrator to open **Admin → Image Manager** in the same Agoge site. Choose **Sync**, allow a few minutes for the background task, then choose **Refresh**.
3. Confirm that the desired public image is marked **Enabled**. Select it and choose **Enable** if needed, then **Refresh** to confirm. Disabled public images are excluded from the creation selector.
4. Reload the server creation page and select the base image.

The public catalog is synchronized into each child project's database. A shared image project setting does not populate this catalog. If **Sync** fails or the catalog stays empty, the administrator should check the child's Cloud Function logs for `GoogleImageSyncManager` and confirm that its Agoge Pub/Sub function is processing requests. Custom images also need an Agoge image record; creating an image directly in the GCP console alone does not add it to this selector.

An administrator can also select the child project in `python setup.py` and run **Server Images & Build Specs → Synchronize Public OS Images**. This populates the catalog directly and prints errors in the terminal, without waiting for the background function. Full installations run it automatically. See [public OS catalog setup and recovery](../operations/shared-project-setup.md#public-os-image-catalog). New Ubuntu, Debian, and Windows families are enabled by default; other public families require **Enable** in Image Manager. The selector lists available image families, not every historical version.

### If a new server reports no bootable device

Check CPU architecture first. E2 machines require **AMD64 (x86-64)** images.
For an Ubuntu base image, select the AMD64 family for your Ubuntu version, such
as `ubuntu-2404-lts-amd64` from `ubuntu-os-cloud`.
[E2 machine details](https://docs.cloud.google.com/compute/docs/general-purpose-machines#e2_machine_series) ·
[Ubuntu image families](https://docs.cloud.google.com/compute/docs/images/os-details#ubuntu)

The selector displays CPU architecture and disables ARM64 selections for this
form. The API validates the actual source image and machine architecture before
saving or queuing a new server. The Cloud Function checks again before building
a template, including existing records and queued requests. If GCP omits machine
architecture, the check recognizes the documented x86-64 architecture of E2,
N1, and N2 from the returned machine type. Explicit architecture metadata takes
precedence. Other machine families still require architecture metadata, and
missing image architecture always stops the build with an explanation.
Public catalog synchronization fills the architecture field for older records.

If Agoge reports **Cannot determine the CPU architecture of machine type**,
ask your administrator to verify the Compute machine metadata and the site's
API and Cloud Function versions.

GCP's **RUNNING** state means the VM is powered on, not that its operating system has started. Serial messages such as `Boot failed: not a bootable disk` or `No bootable device` indicate failure before SSH or the account setup script can run. Changing the SSH key will not resolve that boot failure.

Ask an administrator to inspect the attached boot disk and serial output. In
these PowerShell commands, replace `INSTANCE`, `BOOT_DISK`, `PROJECT` and `ZONE`
with the instance and boot disk values for your site.

```powershell
gcloud compute instances describe INSTANCE --project=PROJECT --zone=ZONE --format="yaml(name,status,disks)"
gcloud compute disks describe BOOT_DISK --project=PROJECT --zone=ZONE --format="yaml(name,creationTimestamp,sourceImage,sourceImageId,sourceSnapshot,sourceSnapshotId,guestOsFeatures,architecture,sizeGb,users)"
gcloud compute instances get-serial-port-output INSTANCE --project=PROJECT --zone=ZONE --port=1 | Select-Object -Last 120
```

Use the disk name shown for `boot: true` and compare its source with the image
selected in Agoge. If `sourceImage` is missing, check the source ID and other
disk metadata. Google can omit the field when the source image was deleted.
[Compute disk reference](https://docs.cloud.google.com/compute/docs/reference/rest/v1/disks)

Agoge keeps the selected base image through the first checkout and switches to
the custom image after check-in. If creation reports an orphaned or incompatible
disk, compare the attached disk's metadata with the selected image.
[Compute instance creation reference](https://docs.cloud.google.com/compute/docs/reference/rest/v1/instances/insert)

To recover after pulling these fixes:

1. Have the administrator deploy the updated **React application, API, and Cloud Function** to the affected child project. Run **Server Images & Build Specs → Synchronize Public OS Images** in setup to refresh architecture metadata in the public catalog.
2. Create a replacement template with a **new server name**, such as `wireguard-server-v2`, and select the intended Ubuntu **AMD64** image for an `e2` VM. A new name avoids reusing the failed disk.
3. Confirm Ubuntu boots and SSH works before configuring and checking in the replacement.
4. Retain the failed VM and disk for inspection. Restarting does not recreate or repair the disk, and the new safeguard does not delete it automatically. Stop the failed VM while it is not being inspected.

If the disk is ARM64 and the VM is E2, recovery requires a fresh AMD64 image
and disk. Increasing disk size, changing SSH keys, or toggling Secure Boot
does not convert an ARM operating system into an x86 operating system.

## Manage lab files

Open **Teachers → Manage Servers → Lab files** for Raspberry Pi disk images, configuration files, and other files you maintain for a physical lab. Agoge stores them in a shared project so instructors at connected sites can download published versions. Use your usual Raspberry Pi imaging or configuration tool to apply the downloaded file to the lab equipment.

1. Select **Upload file**, choose the file type and the file to upload, and enter a name and description you and other instructors can recognize. For a Raspberry Pi image, include the board model and architecture so others can choose a compatible image.
2. Use **Check out** on a file managed by your site. Work on the downloaded copy with your usual tools. The status shows when the checkout expires. Other instructors can still download the current published version during checkout.
3. Choose **Check in**, select your updated file, and add a change note. Agoge verifies the file size and checksum before publishing the version to all connected sites. Choose **Cancel checkout** to release the checkout and keep the current version.
4. Open **Version history** to download a previous version. Instructors at the managing site can also make a previous version current. You can copy a file managed elsewhere into a separate catalog entry that your site manages. Both the original and the published copy are available across connected sites.

The upload dialog shows checksum preparation, bytes sent by the browser, bytes confirmed by Cloud Storage, and final verification. If the connection stalls, the dialog shows when Agoge will check where to resume. To stop temporarily, choose **Pause upload**. Keep the dialog open with the same file and change note, then choose **Resume upload**. Agoge checks how much Cloud Storage saved before sending more data.

If the browser misses the response to the final chunk, Agoge checks the stored file's size and checksum and publishes it when both match. If you already closed the dialog, open **Lab files** while your checkout is active and choose **Verify and publish** beside the pending filename. This also works for a completed upload from before the update. If Cloud Storage still has only a partial file and the original dialog is closed, use **Check in** to select and send the file again.

If the problem repeats, send your administrator the file size, the last confirmed amount, and the error shown in the dialog. For a storage setup message, ask them to open **Admins → Project Settings → Shared Lab files** and select **Check connection**. [Lab files setup](../operations/shared-project-setup.md#lab-files-storage)

## Create, restore, and delete snapshots

Snapshots preserve server disk state before risky changes. They are useful recovery points, but they are not a substitute for exporting important learner work.

### Snapshot selected learner Workouts

1. Open the Lab and select one or more rows in **Student Lab Workouts**.
2. Click **Snapshot**.
3. Wait for the request to finish. Agoge snapshots the servers in each selected Workout.

### Manage snapshots for one Workout

1. Open the row action **Manage Workout Snapshots**.
2. Select the tab for the server you want to manage.
3. Click **Snapshot** to create a new snapshot.
4. To restore, select one snapshot row and click **Restore**.
5. To remove an unneeded snapshot, select it and click **Delete**.

Snapshot, restore, and delete requests can take up to several minutes. A restore replaces the server's current disk state with the selected snapshot. Coordinate with the learner, save needed work, and stop active work before restoring.

Template server snapshots are available from **Manage Servers** while the image is checked out and use the same per-server Snapshot Manager.

## Troubleshooting

| Problem | Checks |
| --- | --- |
| Learner receives an invalid join-code message | Confirm the copied code, verify the Lab is active, and have the learner remove accidental spaces |
| Learner cannot claim a seat | Check **Capacity** and the configured maximum; confirm that the email has not already been entered differently |
| Workout stays in a build state | Allow 5–10 minutes for normal provisioning, then refresh and inspect the state |
| Workout is **Broken** | Review available status details; use Rebuild only after confirming the learner's replaceable work, or contact the deployment administrator |
| **Connect** is disabled | The Workout must be **Running**, and direct access may still be configuring for the learner's current public IP |
| Direct RDP or SSH fails | Ask the learner to refresh after a Wi-Fi, VPN, or hotspot change; verify **Access Configuration** and try Guacamole |
| Lab is already **Expired** | Normal instructor controls cannot extend it after expiration; contact the deployment administrator if recovery is required |
| New builds exceed cloud limits | Reduce concurrent Workouts, stop unused resources, and ask the administrator to review project quotas |
