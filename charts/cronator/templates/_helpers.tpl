{{/*
Expand the name of the chart.
*/}}
{{- define "cronator.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "cronator.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "cronator.labels" -}}
helm.sh/chart: {{ include "cronator.chart" . }}
{{ include "cronator.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels.
*/}}
{{- define "cronator.selectorLabels" -}}
app.kubernetes.io/name: {{ include "cronator.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Chart name + version.
*/}}
{{- define "cronator.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Image tag: explicit value wins, otherwise the chart's appVersion.
*/}}
{{- define "cronator.imageTag" -}}
{{- default .Chart.AppVersion .Values.image.tag }}
{{- end }}

{{/*
Name of the Secret carrying ADMIN_PASSWORD / SECRET_KEY / DATABASE_URL:
the pre-created one when existingSecret is set, otherwise ours.
*/}}
{{- define "cronator.secretName" -}}
{{- default (include "cronator.fullname" .) .Values.existingSecret }}
{{- end }}

{{/*
External DATABASE_URL: `database.url` overrides the composed form.
Note the password is interpolated verbatim — URL-encode it here, or
set database.url outright when it contains special characters.
*/}}
{{- define "cronator.databaseURL" -}}
{{- if .Values.database.url }}
{{- .Values.database.url }}
{{- else }}
{{- printf "postgresql+asyncpg://%s:%s@%s:%d/%s" .Values.database.username .Values.database.password .Values.database.host (.Values.database.port | int) .Values.database.name }}
{{- end }}
{{- end }}

{{/*
ServiceAccount name.
*/}}
{{- define "cronator.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "cronator.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}
