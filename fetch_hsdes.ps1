<#
.SYNOPSIS
    Bulk-fetch HSD-ES article fields used by the DMR BIOS release note.

.DESCRIPTION
    Queries https://hsdes-api.intel.com/rest/article/<id> with Windows integrated
    authentication for every requested ID and writes a JSON map of the fields the
    release note needs (release, component, parent, title, ...).

    All IDs are fetched in a single PowerShell process so the per-process startup
    and auth handshake cost is paid once.

.EXAMPLE
    powershell -NoProfile -File fetch_hsdes.ps1 -IdFile ids.txt -Out hsdes.json
#>
param(
    [Parameter(Mandatory = $true)][string]$IdFile,
    [Parameter(Mandatory = $true)][string]$Out
)

$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

# TLS 1.2 for older PowerShell hosts.
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

$ids = Get-Content -Path $IdFile | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^\d+$' } | Select-Object -Unique

$result = @{}
$i = 0
foreach ($id in $ids) {
    $i++
    Write-Host ("[{0}/{1}] HSDES {2}" -f $i, $ids.Count, $id)
    try {
        $r = Invoke-RestMethod -Uri "https://hsdes-api.intel.com/rest/article/$id" `
                               -UseDefaultCredentials -UseBasicParsing -TimeoutSec 60
        $d = $r.data[0]
        if (-not $d) { $result[$id] = @{ error = 'no data' }; continue }

        # Field names vary by tenant/subject; probe a few spellings.
        function Get-Field($obj, [string[]]$names) {
            foreach ($n in $names) {
                $p = $obj.PSObject.Properties[$n]
                if ($p -and $p.Value -ne $null -and "$($p.Value)".Trim() -ne '') { return "$($p.Value)".Trim() }
            }
            return ''
        }

        $subject = Get-Field $d @('subject')
        $tenant  = Get-Field $d @('tenant')
        $prefix  = if ($tenant -and $subject) { "$tenant.$subject." } else { '' }

        $result[$id] = @{
            id                    = "$($d.id)"
            title                 = Get-Field $d @('title')
            subject               = $subject
            tenant                = $tenant
            status                = Get-Field $d @('status')
            release               = Get-Field $d @('release')
            release_affected      = Get-Field $d @('release_affected')
            component             = Get-Field $d @('component')
            component_affected    = Get-Field $d @('component_affected')
            parent_id             = Get-Field $d @('parent_id')
            parent_subject        = Get-Field $d @("${prefix}parent_subject", 'parent_subject')
            bios_interface_impact = Get-Field $d @("${prefix}bios_interface_impact", 'bios_interface_impact')
            code_review_link      = Get-Field $d @("${prefix}code_review_link", 'code_review_link')
            fw_subcomponent       = Get-Field $d @("${prefix}fw_subcomponent", 'fw_subcomponent')
        }
    }
    catch {
        $result[$id] = @{ error = "$($_.Exception.Message)" }
    }
}

$result | ConvertTo-Json -Depth 5 | Set-Content -Path $Out -Encoding UTF8
Write-Host ("Wrote {0} records to {1}" -f $result.Count, $Out)
