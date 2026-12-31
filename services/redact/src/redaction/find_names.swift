// 一段文字中的人名（引數為 "address" 時則是地址），由 Apple 裝置端模型找出
// （Foundation Models，macOS 26）。文字由 stdin 傳入，{"names": [...]} 或 {"addresses": [...]} 輸出到
// stdout：鍵名表示回答的是哪個問題，因為在支援地址之前建置的輔助程式只認得第一個；不寫任何東西到磁碟或紀錄，
// 只使用本機的模型，絕不使用 Private Cloud Compute。
// 結束狀態：0 已回答，1 模型拒絕或失敗，2 沒有模型可問。
import Foundation
import FoundationModels

// 措辭在一組資料上選定、在另一組上量測（services/redact/evaluate_names.py）：
// 只能連同新的量測一起改。
let forNames = "找出文字中的人名。地名、公司名不是人名。只輸出人名，每行一個，不要其他文字。沒有人名就輸出「無」。"
// 這一個由 services/redact/evaluate_addresses.py 量測
let forAddresses = "找出文字中所有的住址與地點門牌，包括只寫到鄉鎮、村里和號的。照原文完整抄寫，每行一個，不要其他文字。沒有就輸出「無」。"

@main struct FindNames {
  static func main() async {
    guard #available(macOS 26.0, *), case .available = SystemLanguageModel.default.availability else { exit(2) }
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard let text = String(data: data, encoding: .utf8), !text.isEmpty else { exit(1) }
    let addresses = CommandLine.arguments.dropFirst().first == "address"
    do {
      let session = LanguageModelSession(instructions: addresses ? forAddresses : forNames)
      // 用 `sampling` 而非 `samplingMode`：它在 macOS 26 的 SDK 也能建置
      let options = GenerationOptions(sampling: .greedy, maximumResponseTokens: 1000)
      let reply = try await session.respond(to: text, options: options)
      // 地址保留兩端的數字：12 Main Street、3樓之2
      let marks = CharacterSet(charactersIn: addresses ? " -•、，。*" : " -•、，。*0123456789.")
      let found = reply.content.split(separator: "\n").map { $0.trimmingCharacters(in: marks) }
        .filter { !$0.isEmpty && $0 != "無" }
      let answer = try JSONSerialization.data(withJSONObject: [addresses ? "addresses" : "names": found])
      FileHandle.standardOutput.write(answer)
    } catch {
      exit(1)  // 不用錯誤的描述：它可能引用文字
    }
  }
}
