// 새 공고가 뜨면 이메일로 알려주는 Google Apps Script
//
// 직접 실행하는 함수는 두 개예요.
// - sendTestMail: 시험 메일 보내기
// - startHourlyCheck: 1시간마다 자동 확인 시작하기 (한 번만 실행)

const JOBS_URL = "https://phylloxera-0921.github.io/gongik-job/data/jobs.json";
const SITE_URL = "https://phylloxera-0921.github.io/gongik-job/";
const KNOWN_IDS = "knownIds"; // 이미 본 공고 번호를 저장하는 이름
const MAX_KNOWN_IDS = 1000; // 저장 공간이 넘치지 않게 정한 개수

// ===== 직접 실행하는 함수 =====

// 시험 메일 보내기. 이미 본 공고 기록은 바꾸지 않아요.
function sendTestMail() {
  let jobs = loadJobs();
  if (jobs.length === 0) {
    jobs = [{
      organization: "시험 기관",
      title: "지금은 공고가 없어서 넣은 시험용 공고",
      hireTypes: ["정규직"],
      deadline: "",
      url: SITE_URL,
    }];
  }
  const mail = buildMail(jobs);
  mail.subject = "[시험] " + mail.subject;
  sendMail(mail, getRecipients());
  console.log("시험 메일을 보냈어요. 메일함을 확인해 주세요.");
}

// 지금 공고를 기록하고, 1시간마다 자동으로 확인하게 만들기
function startHourlyCheck() {
  checkNewJobs();

  // 여러 번 실행해도 자동 확인이 하나만 있게 예전 것은 지우기
  for (const trigger of ScriptApp.getProjectTriggers()) {
    if (trigger.getHandlerFunction() === "checkNewJobs") {
      ScriptApp.deleteTrigger(trigger);
    }
  }
  ScriptApp.newTrigger("checkNewJobs").timeBased().everyHours(1).create();
  console.log("1시간마다 자동으로 확인할게요.");
}

// ===== 1시간마다 자동으로 실행되는 함수 =====

function checkNewJobs() {
  // 동시에 두 번 실행돼서 같은 메일이 두 통 가는 것을 막기
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) {
    console.log("이미 확인하는 중이라 이번에는 건너뛸게요.");
    return;
  }

  try {
    const jobs = loadJobs();
    const knownIds = loadKnownIds();

    // 첫 실행이면 기록만 하고 끝내기
    if (knownIds === null) {
      saveKnownIds(jobs, []);
      console.log(`첫 실행이라 공고 ${jobs.length}개를 기록만 했어요.`);
      return;
    }

    const newJobs = findNewJobs(jobs, knownIds);
    if (newJobs.length === 0) {
      console.log("새 공고가 없어요.");
      return;
    }

    // 메일이 실패하면 여기서 멈춰서 기록되지 않아요. 그래서 다음에 다시 시도해요.
    sendMail(buildMail(newJobs), getRecipients());
    saveKnownIds(jobs, knownIds);
    console.log(`새 공고 ${newJobs.length}개를 메일로 보냈어요.`);
  } finally {
    lock.releaseLock();
  }
}

// ===== 새 공고 찾기 =====

function findNewJobs(jobs, knownIds) {
  return jobs.filter((job) => !knownIds.includes(job.id));
}

// ===== 메일 내용 만들기 =====

function buildMail(jobs) {
  const items = jobs.map((job, index) => [
    `${index + 1}. ${job.organization}`,
    job.title,
    `고용형태: ${job.hireTypes.join(", ")}`,
    `마감일: ${formatDeadline(job.deadline)}`,
    `공고 링크: ${job.url || "없음"}`,
  ].join("\n"));

  return {
    subject: `[기계직 채용] 새 공고 ${jobs.length}개`,
    body: items.join("\n\n") + `\n\n전체 공고 보기: ${SITE_URL}`,
  };
}

// 마감일과 D-day (한국 날짜 기준)
function formatDeadline(deadline) {
  if (!deadline) {
    return "마감일 확인 필요";
  }
  const today = Utilities.formatDate(new Date(), "Asia/Seoul", "yyyy-MM-dd");
  const left = (Date.parse(deadline) - Date.parse(today)) / (24 * 60 * 60 * 1000);
  if (left < 0) {
    return `${deadline} (마감됨)`;
  }
  return `${deadline} (${left === 0 ? "D-DAY" : "D-" + left})`;
}

// ===== 받는 사람 정하기 =====

// 스크립트를 실행하는 내 계정의 주소를 목록으로 돌려줘요.
function getRecipients() {
  const email = Session.getEffectiveUser().getEmail();
  if (!email) {
    throw new Error("내 이메일 주소를 읽지 못했어요. 권한을 허용했는지 확인해 주세요.");
  }
  return [email];
}

// ===== 메일 보내기 =====

function sendMail(mail, recipients) {
  for (const recipient of recipients) {
    MailApp.sendEmail(recipient, mail.subject, mail.body);
  }
}

// ===== 공고와 기록 읽고 쓰기 =====

function loadJobs() {
  // 주소 끝에 시각을 붙여서 예전에 저장된 파일 대신 최신 파일 받기
  const response = UrlFetchApp.fetch(`${JOBS_URL}?t=${Date.now()}`, { muteHttpExceptions: true });
  if (response.getResponseCode() !== 200) {
    throw new Error(`공고를 불러오지 못했어요. (HTTP ${response.getResponseCode()})`);
  }
  const jobs = JSON.parse(response.getContentText("UTF-8"));
  if (!Array.isArray(jobs) || !jobs.every((job) => Number.isInteger(job.id))) {
    throw new Error("공고 파일의 모양이 예상과 달라요.");
  }
  return jobs;
}

// 이미 본 공고 번호 목록. 한 번도 저장한 적이 없으면 null
function loadKnownIds() {
  const saved = PropertiesService.getScriptProperties().getProperty(KNOWN_IDS);
  return saved === null ? null : JSON.parse(saved);
}

// 지금 공고 번호를 앞에 두고, 예전 번호는 넘치는 만큼 오래된 것부터 버리기
function saveKnownIds(jobs, knownIds) {
  const ids = [...new Set([...jobs.map((job) => job.id), ...knownIds])].slice(0, MAX_KNOWN_IDS);
  PropertiesService.getScriptProperties().setProperty(KNOWN_IDS, JSON.stringify(ids));
}
