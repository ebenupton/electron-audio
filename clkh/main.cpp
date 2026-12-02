// clkh: a headless Acorn Electron on Clock Signal's core.
//
// The ULA, 6502, bus timing and memory map are CLK's (Machines/Acorn/Electron),
// compiled into this file from this folder's copy so that the machine's state
// can be reached.  No window, no audio device.
//
// Usage: clkh --rompath DIR --media FILE [--shiftbreak N] [--soundlog FILE] CMD...
//   boot SECS            run SECS seconds of emulated time
//   key NAME down|up     press or release a key (SPACE, RETURN, SHIFT ..., letters, digits)
// Options: --soundlog FILE: every write to &FE06 and &FE07, a line each: the
//                        2 MHz cycle, the register (6 or 7), the value in hex
//          --shiftbreak N: SHIFT+BREAK after N cycles (the disc's !BOOT runs)
// Environment: SWFILL, ELKSDLAYOUT, ELKSDDFS7 (below)

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <string>
#include <vector>

#define CLK_HEADLESS
#include "Electron.cpp"	// (this folder's copy of CLK's machine)

#include "Analyser/Static/StaticAnalyser.hpp"

namespace {

using Elk = Electron::ConcreteMachine<false>;

std::string rompath = ".";

ROM::Map fetch(const ROM::Request &request) {
	ROM::Map results;
	for(const auto &description : request.all_descriptions()) {
		for(const auto &name : description.file_names) {
			for(const auto &path : {rompath + "/" + name, rompath + "/" + description.machine_name + "/" + name}) {
				FILE *f = std::fopen(path.c_str(), "rb");
				if(!f) continue;
				std::vector<uint8_t> data(65536);
				data.resize(std::fread(data.data(), 1, data.size(), f));
				std::fclose(f);
				results[description.name] = std::move(data);
				break;
			}
			if(results.count(description.name)) break;
		}
		if(!results.count(description.name)) {
			std::fprintf(stderr, "clkh: missing ROM %s (%s)\n", description.descriptive_name.c_str(),
				description.file_names.empty() ? "?" : description.file_names[0].c_str());
		}
	}
	return results;
}

const std::map<std::string, uint16_t> key_names = {
	{"SPACE", Electron::KeySpace}, {"RETURN", Electron::KeyReturn}, {"LEFT", Electron::KeyLeft},
	{"RIGHT", Electron::KeyRight}, {"UP", Electron::KeyUp}, {"DOWN", Electron::KeyDown},
	{"COLON", Electron::KeyColon}, {"SLASH", Electron::KeySlash}, {"SHIFT", Electron::KeyShift},
	{"CONTROL", Electron::KeyControl}, {"ESCAPE", Electron::KeyEscape}, {"COPY", Electron::KeyCopy}, {"FUNC", Electron::KeyFunc},
	{"DELETE", Electron::KeyDelete}, {"MINUS", Electron::KeyMinus}, {"SEMICOLON", Electron::KeySemiColon},
	{"COMMA", Electron::KeyComma}, {"FULLSTOP", Electron::KeyFullStop}, {"BREAK", Electron::KeyBreak},
	{"A", Electron::KeyA}, {"B", Electron::KeyB}, {"C", Electron::KeyC}, {"D", Electron::KeyD},
	{"E", Electron::KeyE}, {"F", Electron::KeyF}, {"G", Electron::KeyG}, {"H", Electron::KeyH},
	{"I", Electron::KeyI}, {"J", Electron::KeyJ}, {"K", Electron::KeyK}, {"L", Electron::KeyL},
	{"M", Electron::KeyM}, {"N", Electron::KeyN}, {"O", Electron::KeyO}, {"P", Electron::KeyP},
	{"Q", Electron::KeyQ}, {"R", Electron::KeyR}, {"S", Electron::KeyS}, {"T", Electron::KeyT},
	{"U", Electron::KeyU}, {"V", Electron::KeyV}, {"W", Electron::KeyW}, {"X", Electron::KeyX},
	{"Y", Electron::KeyY}, {"Z", Electron::KeyZ},
	{"0", Electron::Key0}, {"1", Electron::Key1}, {"2", Electron::Key2}, {"3", Electron::Key3},
	{"4", Electron::Key4}, {"5", Electron::Key5}, {"6", Electron::Key6}, {"7", Electron::Key7},
	{"8", Electron::Key8}, {"9", Electron::Key9},
};

}

int main(int argc, char **argv) {
	std::vector<std::string> args(argv + 1, argv + argc);
	std::string media;
	long shiftbreak = -1;
	std::string soundlog;
	size_t i = 0;
	while(i + 1 < args.size() && args[i].rfind("--", 0) == 0) {
		if(args[i] == "--rompath") { rompath = args[i + 1]; i += 2; }
		else if(args[i] == "--media") { media = args[i + 1]; i += 2; }
		else if(args[i] == "--soundlog") { soundlog = args[i + 1]; i += 2; }
		else if(args[i] == "--shiftbreak") { shiftbreak = std::atol(args[i + 1].c_str()); i += 2; }
		else { std::fprintf(stderr, "clkh: unknown option %s\n", args[i].c_str()); return 1; }
	}

	Analyser::Static::Acorn::ElectronTarget target;
	target.has_sideways_ram = true;
	if(!media.empty()) {
		auto targets = Analyser::Static::GetTargets(media);
		for(auto &t : targets) {
			if(t->machine == Analyser::Machine::Electron) {
				auto *et = static_cast<Analyser::Static::Acorn::ElectronTarget *>(t.get());
				target.media = et->media;
				target.has_dfs = et->has_dfs;
				target.has_acorn_adfs = et->has_acorn_adfs;
				target.loading_command = et->loading_command;
				target.should_shift_restart = et->should_shift_restart;
			}
		}
		if(target.media.empty()) {	// (a disc the analyser gives the BBC Micro: served by the Plus 3's DFS anyway)
			for(auto &t : targets) if(t->machine == Analyser::Machine::BBCMicro) {
				auto *bt = static_cast<Analyser::Static::Acorn::BBCMicroTarget *>(t.get());
				target.media.disks = bt->media.disks; target.has_dfs = true;
			}
		}
		if(target.media.empty()) { std::fprintf(stderr, "clkh: no Electron media in %s\n", media.c_str()); return 1; }
	}

	std::unique_ptr<Elk> m;
	try {
		m = std::make_unique<Elk>(target, fetch);
	} catch(...) {
		std::fprintf(stderr, "clkh: could not build the machine (ROMs?)\n");
		return 1;
	}
	{
		auto opts = m->get_options();
		auto *o = dynamic_cast<Electron::Machine::Options *>(opts.get());
		o->quick_load = true;
		m->set_options(opts);
	}
	// (--shiftbreak N: SHIFT+BREAK after N cycles; 0: none, even for a disc
	// the analyser would boot)
	if(shiftbreak >= 0) m->shift_restart_counter_ = int(shiftbreak);
	// SWFILL (environment): fill every writable sideways RAM slot before boot:
	// a number = that byte, "rand" (or "rand:SEED") = pseudo-random bytes, as a
	// real machine's banks hold whatever was there before
	if(const char *sf = std::getenv("SWFILL")) {
		uint32_t seed = 12345;
		const bool rnd = std::strncmp(sf, "rand", 4) == 0;
		if(rnd && sf[4] == ':') seed = uint32_t(std::strtoul(sf + 5, nullptr, 0));
		const uint8_t fill = rnd ? 0 : uint8_t(std::strtoul(sf, nullptr, 0));
		for(int sl = 0; sl < 16; sl++) {
			if(!m->rom_write_masks_[sl] || m->rom_inserted_[sl]) continue;
			for(int a = 0; a < 16384; a++) {
				if(rnd) { seed = seed * 1103515245u + 12345u; m->roms_[sl][a] = uint8_t(seed >> 16); }
				else m->roms_[sl][a] = fill;
			}
		}
	}
	// ELKSDLAYOUT (environment): the ElkSD128's slots: ROMs (read-only, with a
	// header) in 12, 14 and 15, nothing in 13, MMFS's bank in 7 (a header, its
	// bottom 13.5K locked), sideways RAM in 0-6
	if(std::getenv("ELKSDLAYOUT")) {
		for(int s : {7, 12, 14, 15}) {
			if(s == 7 && std::getenv("ELKSDDFS7")) continue;	// (the DFS is there)
			uint8_t *r = m->roms_[s];
			std::fill(r, r + 16384, 0xff);
			const uint8_t hdr[] = {0, 0, 0, 0x4c, 0x20, 0x80, 0x82, 0x0f, 1, 'E', 'L', 'K', 'S', 'D', uint8_t('0' + (s % 10)), 0, '(', 'C', ')', 0};
			std::copy(hdr, hdr + sizeof(hdr), r);
			r[0x20] = 0x60;
			if(s != 7) m->rom_write_masks_[s] = false;
		}
		std::fill(m->roms_[13], m->roms_[13] + 16384, 0xff);
		m->rom_write_masks_[13] = false;
		m->elksd_lock7_ = true;
	}
	static FILE *sndf = nullptr;
	if(!soundlog.empty()) {
		sndf = std::fopen(soundlog.c_str(), "w");
		if(!sndf) { std::fprintf(stderr, "clkh: cannot write %s\n", soundlog.c_str()); return 1; }
		m->sound_hook = [](uint64_t c, int r, uint8_t v) { std::fprintf(sndf, "%llu %d %02x\n", (unsigned long long)c, r, v); std::fflush(sndf); };
	}

	for(; i < args.size(); i++) {
		const std::string &cmd = args[i];
		if(cmd == "boot" && i + 1 < args.size()) {
			long n = long(std::atof(args[++i].c_str()) * 2000000);
			while(n > 0) {
				const long step = std::min(n, 2000L);
				m->run_for(Cycles(int(step)));
				n -= step;
			}
		}
		else if(cmd == "key" && i + 2 < args.size()) {
			const std::string name = args[++i];
			const bool down = args[++i] == "down";
			auto k = key_names.find(name);
			if(k == key_names.end()) { std::fprintf(stderr, "clkh: unknown key %s\n", name.c_str()); return 1; }
			m->set_key_state(k->second, down);
		}
		else { std::fprintf(stderr, "clkh: unknown command %s\n", cmd.c_str()); return 1; }
	}
	return 0;
}
