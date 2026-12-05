$windowsChinese = [Globalization.CultureInfo]::CurrentUICulture.TwoLetterISOLanguageName -eq 'zh'
function Get-WindowsText([string]$English, [string]$Chinese) {
    if ($windowsChinese) { return $Chinese }
    return $English
}
