#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

published=(programs database)
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
commit=$(git rev-parse HEAD)

stop() {
	echo "release: $*" >&2
	exit 1
}

check() {
	local tag=$1 workflow green
	[ "$tag" = "v$version" ] || stop "the tag is $tag, and pyproject.toml has version $version"
	git merge-base --is-ancestor "$commit" origin/main || stop "$commit is not on main"
	for workflow in verify integration; do
		green=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/$workflow.yml/runs?head_sha=$commit&branch=main&event=push&status=success" --jq .total_count)
		[ "$green" -gt 0 ] || stop "$workflow has not passed on main for $commit"
	done
	echo "$tag is $commit on main, and verify and integration passed there"
}

starts() {
	local image=$1 architecture=$2 container customers tries=60
	case "$image" in
	programs)
		podman run --rm --platform "linux/$architecture" --network none "localhost/$image:$architecture" \
			python -c "import sql_agent.door, sql_agent.model_proxy, sql_agent.sql_service"
		;;
	database)
		container=$(podman run --detach --rm --platform "linux/$architecture" --network none \
			--env POSTGRES_DB=wholesaler --env POSTGRES_PASSWORD_FILE=/proc/sys/kernel/random/uuid "localhost/$image:$architecture")
		until podman exec "$container" pg_isready --quiet --host=127.0.0.1 --dbname=wholesaler; do
			[ $((tries -= 1)) -gt 0 ] || stop "the database did not start"
			sleep 2
		done
		customers=$(podman exec "$container" psql --dbname=wholesaler --tuples-only --no-align --command="SELECT count(*) FROM private.customers")
		[ "$customers" -gt 0 ] || stop "the database has no customers"
		podman stop --time 5 "$container" > /dev/null
		;;
	esac
}

build() {
	local folder=$1 architecture=${2:-$(podman info --format '{{.Host.Arch}}')} image file
	mkdir -p "$folder"
	for image in "${published[@]}" agent; do
		file=$folder/$image-$architecture
		podman build --quiet --no-cache --layers=false --platform "linux/$architecture" --target "$image" --tag "localhost/$image:$architecture" \
			--label "org.opencontainers.image.version=$version" --label "org.opencontainers.image.revision=$commit" .
		podman save --quiet --format oci-dir --output "$file" "localhost/$image:$architecture"
		if [ "$image" = agent ]; then
			scripts/scan_image.sh "$file"
			rm -r "$file"
		else
			scripts/scan_image.sh "$file" "$file.spdx.json"
			starts "$image" "$architecture"
		fi
		echo "$image for $architecture is built and scanned"
	done
}

publish() {
	local folder=$1 registry=$2 image list architecture digest scanned found rows=""
	for image in "${published[@]}"; do
		list=localhost/$image-$version
		scanned=""
		podman manifest create "$list" > /dev/null
		for architecture in amd64 arm64; do
			podman manifest add "$list" "oci:$folder/$image-$architecture" > /dev/null
			scanned+="linux/$architecture $(jq -r '.manifests[0].digest' "$folder/$image-$architecture/index.json")"$'\n'
		done
		podman manifest push --quiet --all --digestfile "$folder/$image.digest" "$list" "docker://$registry/$image:$version"
		digest=$(cat "$folder/$image.digest")
		found=$(podman manifest inspect "$registry/$image@$digest" | jq -r '.manifests[] | "\(.platform.os)/\(.platform.architecture) \(.digest)"' | sort)
		[ "$found"$'\n' = "$scanned" ] || stop "$image in the registry is not what was scanned: $found"
		rows+="| \`$image\` | \`$registry/$image:$version@$digest\` |"$'\n'
	done
	notes "$rows" > "$folder/notes.md"
	cat "$folder/notes.md"
}

notes() {
	cat <<-END
		## Images

		For \`linux/amd64\` and \`linux/arm64\`, built from commit \`$commit\`:

		| Image | Address |
		| --- | --- |
		$1
		\`programs\` has the SQL service, the proxy and the door. \`database\` has PostgreSQL with the sample data. You do not need them to follow the README, since \`compose.yaml\` builds every image from the source.

		The image with the agent and the page is not published. It contains the Claude Agent SDK, with a program that is not open source, so each user builds it.

		sql-agent has the license GPL-3.0-or-later, and its source is this repository at this tag. The images also contain software with other licenses. The files that end in \`.spdx.json\` list the packages that Trivy finds in them, with versions and, for most, the license. Python and PostgreSQL themselves are not in the lists: the \`Dockerfile\` has their versions.
	END
}

case "${1:-} $#" in
"check 2" | "build 2" | "build 3" | "publish 3") "$@" ;;
*) stop "usage: release.sh check <tag> | build <folder> [<architecture>] | publish <folder> <registry>" ;;
esac
