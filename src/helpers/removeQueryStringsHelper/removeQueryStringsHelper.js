const fs = require('fs');
const path = require('path');

const removeQueryStringsHelper = (
  directory,
  match = /\?.*/,
  replace = '',
) => {
  const files = fs.readdirSync(directory);
  const subdirectories = new Set();

  files.filter((file) => {
    const filePath = path.resolve(directory, file);
    const stats = fs.lstatSync(filePath);

    if (stats.isDirectory()) {
      subdirectories.add(file);
      removeQueryStringsHelper(filePath, match, replace);
      return false;
    }

    return file.match(match);
  }).forEach((file) => {
    const filePath = path.join(directory, file);
    const newFile = file.replace(match, replace);
    // A page linked without its trailing slash (/about?ref=x) can be saved beside its own directory
    const newFilePath = subdirectories.has(newFile)
      ? path.join(directory, newFile, 'index.html')
      : path.join(directory, newFile);

    fs.renameSync(filePath, newFilePath);
  });
};

module.exports = removeQueryStringsHelper;
