# Build from the repo root or from tools/fakedevice:  docker build -t techo5-fakedevice tools/fakedevice
FROM golang:1.27-alpine@sha256:116c17d8c68fa18fe4d06e6701246279c4640780f2b45d91282fa33b3bc8e3b1 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o /fakedevice .

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /fakedevice /fakedevice
# API ports 6053.., debug HTTP on port+1000. mDNS needs --network host.
ENTRYPOINT ["/fakedevice"]
CMD ["--count", "3", "--port", "6053"]
